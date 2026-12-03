/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { CmkApiError } from 'cmk-ui-library/lib/error'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type Ref, type ShallowRef, reactive, ref, shallowRef, toRaw } from 'vue'

import type { MapConfigApi, SignedBytes, SignedMap } from '@/maps/api/mapConfig'
import type { MapStatesApi } from '@/maps/api/mapStates'
import { isAutoObjectId, isAutoSourceHostId, isGridMemberId } from '@/maps/api/wire'
import { isConflict, saveFailureText } from '@/maps/shared/errorText'
import type {
  CfgImport,
  FolderTreeView,
  MapAccess,
  MapBulkDeleteResult,
  MapConfig,
  MapElement,
  MapEnvelope,
  MapRead,
  RenderMode,
  ServiceLayout
} from '@/maps/types/api'
import { hasAutoSource, newMapView } from '@/maps/utils/model'
import { getEffectiveObjectType } from '@/maps/utils/naming'

/** Edits are optimistic and coalesced; this is how long a burst is collected. */
const SAVE_DEBOUNCE_MS = 400
/**
 * An editor saves on every drop, and every open view fetches what it saved.
 * Views collect the saves of a few seconds and spread their fetches, so a map
 * on many walls does not send the GUI a burst per drop.
 */
const SHOW_SAVED_DELAY_MS = 2000
const SHOW_SAVED_SPREAD_MS = 1000

function withoutAutoSourceHosts(objects: MapConfig['objects']): MapConfig['objects'] {
  return objects.filter((object) => !isAutoSourceHostId(object.id))
}

/**
 * The map to render, its links captioned with the titles the GUI resolved.
 * Stamped here rather than where a link is rendered, so the first paint and
 * every place a link shows (caption, hover, context menu, aria label) agree.
 *
 * A link whose target is gone or not visible has no title. Who may edit the
 * map reads it by the id it stores, to mend it; to anyone else it stays
 * unnamed, as an object they may not see the state of does.
 */
function captioned(signed: SignedMap): MapConfig {
  const cfg = signed.config
  const fallback = (name: string) => (signed.access.can_edit ? name : null)
  cfg.objects = cfg.objects.map((object) =>
    getEffectiveObjectType(object) === 'map' && object.map_name
      ? {
          ...object,
          map_title: signed.map_link_titles[object.map_name] ?? fallback(object.map_name)
        }
      : object
  )
  return cfg
}

/** A save refused as made on a version older than the stored one. */
export interface SaveConflict {
  name: string
  failure: unknown
}

/** ``restored``: the stored version shown again after a save was refused. */
export type SavedListener = (name: string, signed: SignedBytes, restored: boolean) => void

/** The view fields an operator can change from the map itself. */
export interface ViewChoices {
  problems_only?: boolean
  /** The saved filter the viewer's choice was made over; once it changes, the choice lapses. */
  problems_only_saved?: boolean
  service_layout?: ServiceLayout
  default_view?: FolderTreeView['default_view']
}

/**
 * The maps themselves: the list, the one that is open, and everything that
 * writes one.
 *
 * The editor mutates the open map in place and asks for a save; the whole map is
 * then persisted, debounced, through the REST API. Per-operation writes would
 * turn a drag across the canvas into a burst of requests.
 */
export class MapService {
  public readonly maps: Ref<MapRead[]> = ref([])
  public readonly currentMap: Ref<MapConfig | null> = ref(null)
  /** Ownership, sharing and the viewer's rights on the open map. */
  public readonly currentMapAccess: Ref<MapAccess | null> = ref(null)
  public readonly loading: Ref<boolean> = ref(false)
  public readonly error: Ref<string | null> = ref(null)
  /** Why the last save failed; the map stays open with it. */
  public readonly saveError: Ref<{ text: TranslatedString } | null> = ref(null)
  /**
   * The open map was saved elsewhere since it was shown, so its edits are kept,
   * unsaved, until the operator reloads it or overwrites the other save.
   */
  public readonly saveConflict: ShallowRef<SaveConflict | null> = shallowRef(null)
  /**
   * Where the open map's auto-source hosts are: ``loading`` from the load of a
   * geo map with an auto source until {@link loadAutoObjects} settles. Only
   * ``loaded`` means an empty answer is no hosts.
   */
  public readonly autoObjects: Ref<'none' | 'loading' | 'loaded' | 'failed'> = ref('none')
  /**
   * What an operator chose to look at on a map that takes no writes, by map
   * name. Read-only means "this map is not rewritten", not "the operator may not
   * choose what to look at", so the choice is kept here instead -- for as long
   * as the app lives, and no longer: a reconnected custom element starts over.
   */
  public readonly sessionViewChoices: Map<string, ViewChoices> = reactive(new Map())

  private saveTimer: ReturnType<typeof setTimeout> | null = null
  private showSavedTimer: ReturnType<typeof setTimeout> | null = null
  private lastSaved: { name: string; sig: string } | null = null
  /**
   * The map captured when the debounce was armed. Persisting this reference
   * rather than whatever is open when it fires means a map switch inside the
   * debounce window still saves the edited map — the editor mutates this same
   * object, so it stays current.
   */
  private pendingSaveMap: MapConfig | null = null
  /**
   * Monotonic, so overlapping loads cannot let a slower earlier one publish after
   * a rapid switch. The view is reused across maps rather than remounted.
   */
  private fetchSeq = 0
  private autoObjectsSeq = 0
  private prefetched: { name: string; signed: Promise<SignedMap> } | null = null
  /** The signature of the saved version the open map shows. */
  private shownSig: string | null = null
  /**
   * What ``saveConflict`` shows, read here instead: a read of the ref inside a
   * caller's effect, such as the one loading the open map, would make it follow it.
   */
  private conflict: SaveConflict | null = null
  /** By map name, the ETag of the version its next save is made on. */
  private readonly etags = new Map<string, string>()
  /** One save after the other, so each is made on the version the one before stored. */
  private saving: Promise<unknown> = Promise.resolve()
  private persists = 0
  private readonly savedListeners = new Set<SavedListener>()

  public constructor(
    private readonly api: Pick<
      MapConfigApi,
      'create' | 'update' | 'list' | 'get' | 'delete' | 'parseCfg'
    >,
    private readonly statesApi: Pick<MapStatesApi, 'fetchAutoObjects'>
  ) {}

  public async fetchMaps(): Promise<void> {
    const { _t } = usei18n()
    this.loading.value = true
    this.error.value = null
    try {
      this.maps.value = await this.api.list()
    } catch (e: unknown) {
      this.error.value = e instanceof Error ? e.message : _t('Failed to load maps')
    } finally {
      this.loading.value = false
    }
  }

  /**
   * The map list for a view that does not show it: it raises no spinner and
   * leaves the shown map's error alone.
   */
  public async ensureMaps(): Promise<MapRead[]> {
    if (this.maps.value.length === 0) {
      return this.reloadMaps()
    }
    return this.maps.value
  }

  /** The map list read anew, as ``ensureMaps`` does, for a view that does not show it. */
  public async reloadMaps(): Promise<MapRead[]> {
    this.maps.value = await this.api.list()
    return this.maps.value
  }

  /**
   * Starts loading a map before the view that shows it is mounted, so the
   * request runs alongside the view's code and the session. ``fetchMap`` takes it
   * over once for the same name.
   */
  public prefetch(name: string): void {
    const signed = this.api.get(name)
    this.prefetched = { name, signed }
    // The session may still recover (its fetch retries); a load that failed
    // before that is not the answer for the map.
    signed.catch(() => {
      if (this.prefetched?.signed === signed) {
        this.prefetched = null
      }
    })
  }

  /**
   * Loads a map. ``onSigned`` gets the signature before the map is rendered, so
   * the live connection starts without waiting for the canvas.
   */
  public async fetchMap(name: string, onSigned?: (signed: SignedBytes) => void): Promise<void> {
    const { _t } = usei18n()
    const seq = ++this.fetchSeq
    this.loading.value = true
    this.error.value = null
    this.currentMap.value = null
    this.currentMapAccess.value = null
    this.shownSig = null
    this.autoObjects.value = 'none'
    if (this.conflict) {
      // Left without a choice: the edits it kept go with the map.
      this.setConflict(null)
      this.pendingSaveMap = null
    }
    try {
      const prefetched = this.prefetched?.name === name ? this.prefetched.signed : null
      this.prefetched = null
      const signed = await (prefetched ?? this.api.get(name))
      if (seq !== this.fetchSeq) {
        return
      }
      const cfg = captioned(signed)
      this.currentMapAccess.value = signed.access
      if (onSigned) {
        // The signed bytes, not ``currentMap``: that one gets client-only extras
        // (merged geo map auto-objects) the daemon inflates itself.
        onSigned({ config_b64: signed.config_b64, sig: signed.sig })
        // Rendering a large map blocks the thread; yielding first lets the
        // connect reach the network before it.
        await new Promise((resolve) => setTimeout(resolve, 0))
        if (seq !== this.fetchSeq) {
          return
        }
      }
      this.autoObjects.value = hasAutoSource(cfg.view) ? 'loading' : 'none'
      this.currentMap.value = cfg
      this.shownSig = signed.sig
      this.etags.set(name, signed.etag)
    } catch (e: unknown) {
      if (seq === this.fetchSeq) {
        this.error.value = e instanceof Error ? e.message : _t('Failed to load map')
      }
    } finally {
      if (seq === this.fetchSeq) {
        this.loading.value = false
      }
    }
  }

  /**
   * Shows the open map as it was saved elsewhere. A view that shows that
   * version already, or holds edits it has not saved yet, keeps what it shows.
   * A view that cannot load it keeps its own until the next save.
   */
  public showSaved(name: string, sig: string): void {
    this.lastSaved = { name, sig }
    this.showSavedTimer ??= setTimeout(
      () => {
        this.showSavedTimer = null
        const saved = this.lastSaved!
        this.lastSaved = null
        this.loadSaved(saved.name, saved.sig).catch(() => undefined)
      },
      SHOW_SAVED_DELAY_MS + Math.random() * SHOW_SAVED_SPREAD_MS
    )
  }

  /** Drops a save still waiting to be shown, for a view that left the map or edits it. */
  public cancelShowSaved(): void {
    if (this.showSavedTimer) {
      clearTimeout(this.showSavedTimer)
      this.showSavedTimer = null
    }
    this.lastSaved = null
  }

  /** ``sig`` ``null`` shows the stored version again even where it is shown already. */
  private async loadSaved(name: string, sig: string | null): Promise<void> {
    const unchanged = () =>
      this.currentMap.value?.name !== name ||
      (sig !== null && this.shownSig === sig) ||
      this.pendingSaveMap !== null
    if (unchanged()) {
      return
    }
    const seq = this.fetchSeq
    const persists = this.persists
    const signed = await this.api.get(name)
    if (
      seq !== this.fetchSeq ||
      persists !== this.persists ||
      unchanged() ||
      (sig !== null && signed.sig === this.shownSig)
    ) {
      return
    }
    const cfg = captioned(signed)
    // The objects the daemon adds are not stored; they stay until it says otherwise.
    cfg.objects.push(
      ...this.currentMap.value!.objects.filter((object) => isAutoObjectId(object.id))
    )
    this.currentMapAccess.value = signed.access
    this.currentMap.value = cfg
    this.shownSig = signed.sig
    this.etags.set(name, signed.etag)
    if (sig === null) {
      // The daemon may still hold the refused edit; it is to show this version.
      this.notifySaved(name, signed, true)
    }
    await this.loadAutoObjects(name, true)
  }

  public onSaved(listener: SavedListener): () => void {
    this.savedListeners.add(listener)
    return () => this.savedListeners.delete(listener)
  }

  /**
   * Merges a geo map's auto-source hosts into the open map, so the canvas, the
   * drawer and the stream all see one object list. The daemon inflates them from
   * the config it was handed, so this only works once the map is registered:
   * without that, the hosts will not come. Replaces an earlier merge rather
   * than adding to it, and drops it from a map whose auto source was removed.
   */
  public async loadAutoObjects(name: string, registered: boolean): Promise<void> {
    // Only the latest load is merged: an earlier one may answer last.
    const seq = ++this.autoObjectsSeq
    const current = this.currentMap.value
    if (current?.name !== name) {
      return
    }
    if (!hasAutoSource(current.view)) {
      // Left alone without any: a new array would redraw the canvas for nothing.
      if (current.objects.some((object) => isAutoSourceHostId(object.id))) {
        current.objects = withoutAutoSourceHosts(current.objects)
      }
      this.autoObjects.value = 'none'
      return
    }
    if (!registered) {
      this.autoObjects.value = 'failed'
      return
    }
    this.autoObjects.value = 'loading'
    try {
      const auto = await this.statesApi.fetchAutoObjects(name)
      const map = this.currentMap.value
      if (seq !== this.autoObjectsSeq || map?.name !== name) {
        return
      }
      map.objects = [...withoutAutoSourceHosts(map.objects), ...auto]
      this.autoObjects.value = 'loaded'
    } catch (error: unknown) {
      if (seq === this.autoObjectsSeq && this.currentMap.value?.name === name) {
        this.autoObjects.value = 'failed'
      }
      throw error
    }
  }

  /**
   * Puts the objects the grids of a static map add into the open map, in place
   * of the ones shown so far. Like the auto-source hosts they are never saved.
   */
  public showGridMembers(name: string, members: MapElement[]): void {
    const map = this.currentMap.value
    if (map?.name !== name) {
      return
    }
    const shown = map.objects.filter((object) => isGridMemberId(object.id))
    // The same members, in the same order, would only make every object render again.
    if (
      shown.length === members.length &&
      shown.every((object, i) => toRaw(object) === toRaw(members[i]))
    ) {
      return
    }
    map.objects = [...map.objects.filter((object) => !isGridMemberId(object.id)), ...members]
  }

  /**
   * The pagetype capability the backend stamps on the open map: admin rights
   * ride in via "edit foreign maps", not via configure/admin status.
   */
  public mayEdit(name: string): boolean {
    return this.currentMap.value?.name === name && this.currentMapAccess.value?.can_edit === true
  }

  public async getMap(name: string): Promise<MapConfig> {
    return (await this.api.get(name)).config
  }

  public async getSignedMap(name: string): Promise<SignedMap> {
    return this.api.get(name)
  }

  /** Shows the map as it is saved, for a view the daemon refused an older version of. */
  public showStored(name: string): Promise<void> {
    return this.loadSaved(name, null)
  }

  /** Answers a save conflict by showing the other save, dropping the kept edits. */
  public async reloadOnConflict(): Promise<void> {
    const conflict = this.conflict
    if (!conflict) {
      return
    }
    this.setConflict(null)
    this.pendingSaveMap = null
    await this.loadSaved(conflict.name, null)
  }

  /** Answers a save conflict by storing the kept edits over the other save. */
  public async overwriteOnConflict(): Promise<void> {
    const conflict = this.conflict
    if (!conflict) {
      return
    }
    this.setConflict(null)
    const map = this.pendingSaveMap ?? this.currentMap.value
    this.pendingSaveMap = null
    if (map?.name === conflict.name) {
      this.report(await this.persist(map, '*'))
    }
  }

  public scheduleSave(): void {
    this.pendingSaveMap = this.currentMap.value
    if (this.conflict) {
      return
    }
    if (this.saveTimer) {
      clearTimeout(this.saveTimer)
    }
    this.saveTimer = setTimeout(() => {
      this.saveTimer = null
      const map = this.pendingSaveMap
      this.pendingSaveMap = null
      if (map) {
        const saving = this.persist(map)
        const persists = this.persists
        void saving.then((failure) => {
          this.report(failure)
          if (isRefused(failure) && persists === this.persists) {
            // Nothing else takes the refused edit back, so every later save would carry it.
            this.loadSaved(map.name, null).catch(() => undefined)
          }
        })
      }
    }, SAVE_DEBOUNCE_MS)
  }

  /**
   * Sends what is still debounced and stops the timer. Not awaited: teardown
   * is synchronous, and the request outliving the app is the point.
   */
  public dispose(): void {
    this.cancelShowSaved()
    void this.flushSave()
  }

  /**
   * Persists at once, cancelling a pending debounce — for navigating away.
   * Resolves to what failed, if anything did; ``quiet`` leaves telling the
   * operator to a caller that answers the failure itself.
   */
  public async flushSave({ quiet = false }: { quiet?: boolean } = {}): Promise<unknown> {
    if (this.saveTimer) {
      clearTimeout(this.saveTimer)
      this.saveTimer = null
    }
    if (this.conflict) {
      return this.conflict.failure
    }
    const map = this.pendingSaveMap
    this.pendingSaveMap = null
    const failure = map ? await this.persist(map) : null
    if (!quiet) {
      this.report(failure)
    }
    return failure
  }

  private report(failure: unknown): void {
    // A new one each time, so a save refused again for the same reason is told again.
    this.saveError.value =
      // The conflict notice tells of a conflict over the open map.
      failure === null || failure === this.conflict?.failure
        ? null
        : { text: saveFailureText(failure, usei18n()._t('Failed to save map')) }
  }

  public async createMap(
    name: string,
    alias: string,
    connectionId = 'live_1',
    mapType = 'static',
    iconSize?: number | null,
    renderMode: RenderMode = 'default'
  ): Promise<MapConfig> {
    const cfg: MapConfig = {
      name,
      alias,
      connection_id: connectionId,
      icon_size: iconSize ?? null,
      rotation_interval: 0,
      sort_order: 0,
      click_action: 'link',
      background_style: 'single',
      background_position: 'top_left',
      render_mode: renderMode,
      default_z: 1,
      version: 0,
      view: newMapView(mapType),
      objects: []
    }
    await this.api.create(cfg)
    // Appended rather than re-fetched: the list row is a projection of the
    // config we just sent.
    this.maps.value.push({
      name: cfg.name,
      alias: cfg.alias,
      background_image: cfg.background_image ?? null,
      icon_size: cfg.icon_size ?? null,
      connection_id: cfg.connection_id,
      view_type: cfg.view.type,
      view: cfg.view,
      object_count:
        cfg.objects.length +
        (cfg.view.type === 'presentation' ? (cfg.view.elements?.length ?? 0) : 0),
      rotation_interval: cfg.rotation_interval,
      rotation_pools: cfg.rotation_pools ?? [],
      sort_order: cfg.sort_order,
      click_action: cfg.click_action,
      hide_in_monitor_menu: false,
      hover_template: cfg.hover_template ?? null,
      context_template: cfg.context_template ?? null,
      label_visibility: cfg.label_visibility ?? null,
      label_template: cfg.label_template ?? null,
      render_mode: cfg.render_mode,
      // The creator owns the new map, so may edit and delete it.
      can_edit: true,
      can_delete: true
    })
    return cfg
  }

  public async deleteMap(name: string): Promise<void> {
    await this.api.delete(name)
    this.etags.delete(name)
    this.maps.value = this.maps.value.filter((m) => m.name !== name)
  }

  /**
   * Saves metadata for a map that need not be the open one — the settings dialog
   * runs against any map in the list. Loads the base, merges the changes,
   * persists the whole map and keeps the open map and the list row in step.
   */
  public async saveMapMetadata(
    name: string,
    updates: Partial<MapConfig>,
    envelope?: MapEnvelope
  ): Promise<MapConfig> {
    const open = this.currentMap.value?.name === name ? this.currentMap.value : null
    const base = open ? { config: open, etag: null } : await this.api.get(name)
    const merged: MapConfig = { ...base.config, ...updates }
    const { access, signed, etag, backgroundImage } = await this.queued(() =>
      // The open map's, read once the saves before it stored theirs.
      this.api.update(merged, envelope, base.etag ?? this.etagOf(name))
    )
    this.etags.set(name, etag)
    // The server stores a background under a name of its choice.
    merged.background_image = backgroundImage
    if (open !== null && this.pendingSaveMap === open) {
      // The edits waiting to be saved are in ``merged`` too, which now carries the ETag.
      this.pendingSaveMap = merged
    }
    if (this.currentMap.value?.name === name) {
      this.currentMap.value = merged
      this.currentMapAccess.value = access
      this.shownSig = signed.sig
    }
    const row = this.maps.value.find((m) => m.name === name)
    if (row) {
      row.alias = merged.alias
      row.connection_id = merged.connection_id
      row.icon_size = merged.icon_size ?? null
      row.rotation_interval = merged.rotation_interval
      row.rotation_pools = merged.rotation_pools ?? []
      row.click_action = merged.click_action
      row.render_mode = merged.render_mode
      row.background_image = merged.background_image ?? null
      row.background_color = merged.background_color ?? null
      row.background_style = merged.background_style ?? 'single'
      row.background_position = merged.background_position ?? 'top_left'
      row.hover_template = merged.hover_template ?? null
      row.context_template = merged.context_template ?? null
      row.label_visibility = merged.label_visibility ?? null
      row.label_template = merged.label_template ?? null
      row.view = merged.view
      row.view_type = merged.view.type
      Object.assign(row, access)
    }
    return merged
  }

  /**
   * Stamps a new order onto the maps. The map list sorts by ``sort_order``, so
   * this survives a reload. Saved one by one: reordering is rare and the lists
   * are small.
   */
  public async reorderMaps(order: { name: string; sort_order: number }[]): Promise<void> {
    for (const { name, sort_order: sortOrder } of order) {
      await this.saveMapMetadata(name, { sort_order: sortOrder })
    }
  }

  public async cloneMap(srcName: string, newName: string, alias?: string): Promise<void> {
    const src = await this.getMap(srcName)
    // A clone starts private, and out of the Monitor menu where its source is.
    const hidden = this.maps.value.find((m) => m.name === srcName)?.hide_in_monitor_menu
    await this.api.create(
      { ...src, name: newName, ...(alias ? { alias } : {}) },
      { public: false, hide_in_monitor_menu: hidden ?? false }
    )
    await this.fetchMaps()
  }

  /**
   * Imports a map config. Refuses an existing name unless told to overwrite, so
   * the caller can ask first.
   */
  public async importMapJson(map: MapConfig, overwrite: boolean): Promise<void> {
    if (!overwrite && this.maps.value.some((m) => m.name === map.name)) {
      throw new Error(`Map '${map.name}' already exists`)
    }
    if (overwrite) {
      this.etags.set(map.name, (await this.api.update(map, undefined, '*')).etag)
    } else {
      await this.api.create(map)
    }
    await this.fetchMaps()
  }

  public parseCfg(file: File): Promise<CfgImport> {
    return this.api.parseCfg(file)
  }

  public async bulkDeleteMaps(names: string[]): Promise<MapBulkDeleteResult> {
    const { _t } = usei18n()
    const deleted: string[] = []
    const failed: { name: string; reason: string }[] = []
    for (const name of names) {
      try {
        await this.api.delete(name)
        deleted.push(name)
      } catch (e: unknown) {
        failed.push({ name, reason: e instanceof Error ? e.message : _t('delete failed') })
      }
    }
    if (deleted.length > 0) {
      const removed = new Set(deleted)
      this.maps.value = this.maps.value.filter((m) => !removed.has(m.name))
    }
    return { deleted, failed }
  }

  private notifySaved(name: string, signed: SignedBytes, restored: boolean): void {
    for (const listener of this.savedListeners) {
      listener(name, signed, restored)
    }
  }

  private setConflict(conflict: SaveConflict | null): void {
    this.conflict = conflict
    this.saveConflict.value = conflict
  }

  private etagOf(name: string): string {
    return this.etags.get(name) ?? '*'
  }

  private queued<T>(save: () => Promise<T>): Promise<T> {
    const saved = this.saving.then(save)
    this.saving = saved.catch(() => undefined)
    return saved
  }

  /** Resolves to what failed, or ``null``. ``ifMatch`` defaults to the version shown. */
  private persist(map: MapConfig, ifMatch?: string): Promise<unknown> {
    // Counted when asked for, so a caller's snapshot taken right after sees it.
    this.persists += 1
    return this.queued(async () => {
      const conflict = this.conflict
      if (conflict && ifMatch === undefined && conflict.name === map.name) {
        // Queued behind the save that met the conflict: it would only meet it again.
        return conflict.failure
      }
      try {
        // Updated in place: the server resolves own/foreign/built-in by name and
        // preserves the stored visibility when it is omitted, which is what a
        // routine autosave wants.
        const sent = map.background_image
        const { signed, etag, backgroundImage } = await this.api.update(
          map,
          undefined,
          ifMatch ?? this.etagOf(map.name)
        )
        this.etags.set(map.name, etag)
        if (map.background_image === sent && (sent ?? null) !== backgroundImage) {
          // The server stores a background under a name of its choice; left
          // alone if the map got another one while the save ran.
          map.background_image = backgroundImage
        }
        if (this.currentMap.value === map) {
          this.shownSig = signed.sig
        }
        this.notifySaved(map.name, signed, false)
        return null
      } catch (e: unknown) {
        if (isConflict(e) && this.currentMap.value === map) {
          this.pendingSaveMap = map
          this.setConflict({ name: map.name, failure: e })
        }
        return e
      }
    })
  }
}

/** The server refused what was saved, unlike a save that did not get through. */
function isRefused(failure: unknown): boolean {
  return failure instanceof CmkApiError && [400, 422].includes(failure.statusCode)
}
