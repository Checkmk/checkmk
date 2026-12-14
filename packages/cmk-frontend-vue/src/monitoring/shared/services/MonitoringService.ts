/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type {
  ColumnDef,
  ColumnFiltersState,
  SortingState,
  VisibilityState
} from '@tanstack/vue-table'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { ServiceBase } from 'cmk-ui-library/lib/service/base'
import usePersistentRef from 'cmk-ui-library/lib/usePersistentRef'
import {
  type ComputedRef,
  type Ref,
  type WatchStopHandle,
  computed,
  ref,
  shallowRef,
  watch
} from 'vue'

import type { FieldConditionMap, FilterNode } from '@/monitoring/shared/api/types'
import { DEFAULT_BATCH_SIZE, POLL_INTERVAL_MS } from '@/monitoring/shared/constants'
import type { FilterUrlState } from '@/monitoring/shared/filterState/types'
import {
  columnIdsFromVisibility,
  visibilityFromColumnIds
} from '@/monitoring/shared/tableState/reconcile'
import {
  type ToggleableColumn,
  buildOfferedLimits,
  buildToggleableColumns,
  computeDefaultVisibility
} from '@/monitoring/shared/tableState/schema'
import type { TableState, TableStateSchema } from '@/monitoring/shared/tableState/types'
import {
  DEFAULT_DISPLAY_OPTIONS,
  type DateFormatId,
  type DisplayOptions,
  type RequestedLimit,
  TEXT_WRAPPINGS,
  type TimestampFormatId
} from '@/monitoring/shared/types'

import { FilterStore, type QuickFilter, type QuickFilterConfig } from './FilterStore'
import { useColumnFilterBridge } from './useColumnFilterBridge'

export interface PagedResponse<T> {
  items: T[]
  meta: {
    limit: number | null
    matched: number
    total: number
    /** Offset the returned items start at. Absent for listings that do not page. */
    offset?: number
    /** Highest offset the backend serves. Absent for listings that do not page. */
    maxOffset?: number
    /** Sites that could not be reached; their rows are missing from the items and the counts. */
    unreachable_sites?: string[]
    /** Sites on a version the page does not support; they are not queried, so their rows are missing. */
    unsupported_sites?: string[]
  }
}

export class RowsNotLoadedError extends Error {
  constructor() {
    super('The rows of the current query could not be loaded')
    this.name = 'RowsNotLoadedError'
  }
}

/**
 * The kind of fetch that produces visible rows:
 * - `'foreground'`: initial load or a user action (search/filter/sort) that
 *   replaces the visible rows and should show the loading skeleton.
 * - `'background'`: a refresh-timer poll that silently refreshes the rows.
 */
export type FetchKind = 'foreground' | 'background'

/** The current fetch state: a {@link FetchKind} in flight, or `'idle'`. */
export type FetchState = 'idle' | FetchKind

/** A condition on a field whose column has the same id, so narrowing to it can show that column. */
export type ColumnCondition =
  | FieldConditionMap['groups']
  | FieldConditionMap['labels']
  | FieldConditionMap['contact_groups']
  | FieldConditionMap['contacts']
  | FieldConditionMap['tags']

export interface MonitoringServiceOptions<T> {
  pollIntervalMs?: number | undefined
  /** Column definitions including optional column filters */
  columns?: ColumnDef<T>[]
  /** Quick-filter presets */
  quickFilters?: QuickFilterConfig[]
  limitTiers?: number[]
  mayRemoveLimit?: boolean
  /**
   * The table's URL vocabulary, built by `buildTableStateSchema` from the same
   * `columns`/`limitTiers`/`mayRemoveLimit` also wired to `useUrlTableState`. When
   * given, it is the single source for the ids behind `toggleableColumns`,
   * `defaultColumnVisibility` and `offeredLimits` - `columns`/`limitTiers`/
   * `mayRemoveLimit` are then only consulted for labels and the column-filter
   * bridge. Omit for a listing with no URL persistence, which keeps deriving all
   * three straight from `columns`/`limitTiers`/`mayRemoveLimit`.
   */
  tableStateSchema?: TableStateSchema
  /**
   * Browser-storage key the user's column selection is kept under, built with
   * {@link buildColumnStorageKey}. Omit to keep the selection in memory only.
   */
  columnStorageKey?: string
  /**
   * A validated, already-reconciled table state to seed columns, sort and
   * limit from - typically decoded from the URL. Seeding columns this way
   * never writes to local storage; seeding the limit applies the same
   * unlimited-pauses-refresh coupling `setRequestedLimit` does.
   */
  initialState?: Partial<TableState>
  /**
   * A validated, already-reconciled filter/search state to seed from -
   * typically decoded from the URL. Kept separate from {@link initialState}:
   * this narrows the result set, table state never does.
   */
  initialFilterState?: Partial<FilterUrlState>
  /**
   * Show the hidden columns {@link initialFilterState} filters, as a drill-down asks for. Like
   * a URL's columns, this never writes to local storage.
   */
  showFilteredColumns?: boolean
}

export interface ColumnStorageScope {
  /** The view the columns belong to, e.g. `'all-hosts'`. */
  view: string
  /** Site serving the view. */
  site: string
  /** Logged-in user. */
  userId: string
  /** Edition serving the view, e.g. `'community'`. */
  edition: string
}

/**
 * Key a view's column selection is stored under.
 */
export function buildColumnStorageKey({ view, site, userId, edition }: ColumnStorageScope): string {
  return `monitoring-${view}-columns-${site}-${userId}-${edition}`
}

const DATE_FORMAT_IDS: readonly DateFormatId[] = [
  '%Y-%m-%d',
  '%d.%m.%Y',
  '%m/%d/%Y',
  '%d.%m.',
  '%m/%d'
]
const TIMESTAMP_FORMAT_IDS: readonly TimestampFormatId[] = ['mixed', 'abs', 'rel', 'both', 'epoch']

/**
 * Key a view's "Modify display options" choice is stored under. Same shape as
 * {@link buildColumnStorageKey}: per view/site/user/edition, so e.g. "Services of host"
 * and "All hosts" don't affect each other.
 */
export function buildDisplayOptionsStorageKey({
  view,
  site,
  userId,
  edition
}: ColumnStorageScope): string {
  return `monitoring-${view}-display-options-${site}-${userId}-${edition}`
}

/**
 * Rebuilds display options from what browser storage holds, falling back to the
 * default for anything that isn't one of the offered choices - e.g. storage predating
 * a since-removed format, or corrupted content.
 */
export function sanitizeDisplayOptions(stored: unknown): DisplayOptions {
  if (stored === null || typeof stored !== 'object') {
    return DEFAULT_DISPLAY_OPTIONS
  }
  const entries = stored as Record<string, unknown>
  const dateFormat = DATE_FORMAT_IDS.includes(entries['dateFormat'] as DateFormatId)
    ? (entries['dateFormat'] as DateFormatId)
    : DEFAULT_DISPLAY_OPTIONS.dateFormat
  const timestampFormat = TIMESTAMP_FORMAT_IDS.includes(
    entries['timestampFormat'] as TimestampFormatId
  )
    ? (entries['timestampFormat'] as TimestampFormatId)
    : DEFAULT_DISPLAY_OPTIONS.timestampFormat
  const textWrapping =
    TEXT_WRAPPINGS.find((choice) => choice === entries['textWrapping']) ??
    DEFAULT_DISPLAY_OPTIONS.textWrapping
  return { dateFormat, timestampFormat, textWrapping }
}

/**
 * Rebuild a visibility state from what browser storage holds, keeping only
 * decisions that still mean something: an id that is no longer offered has been
 * renamed, removed or turned into a fixed column since it was stored, so its
 * stale entry must not decide anything. Columns the stored state says nothing
 * about fall back to their default.
 */
function sanitizeVisibility(
  stored: unknown,
  toggleable: ToggleableColumn[],
  defaults: VisibilityState
): VisibilityState {
  const visibility: VisibilityState = { ...defaults }
  if (stored === null || typeof stored !== 'object') {
    return visibility
  }
  const entries = stored as Record<string, unknown>
  for (const column of toggleable) {
    const value = entries[column.id]
    if (typeof value === 'boolean') {
      visibility[column.id] = value
    }
  }
  return visibility
}

export abstract class MonitoringService<T> extends ServiceBase {
  readonly items: Ref<T[]> = shallowRef<T[]>([])
  readonly matched: Ref<number> = ref(0)
  readonly total: Ref<number> = ref(0)
  readonly unreachableSites: Ref<string[]> = shallowRef<string[]>([])
  readonly unsupportedSites: Ref<string[]> = shallowRef<string[]>([])

  readonly offeredLimits: RequestedLimit[]
  readonly requestedLimit: Ref<RequestedLimit>
  /**
   * Offset of the visible page into the matched rows. Stays 0 for listings that
   * are bounded by a limit instead of paged.
   */
  readonly offset: Ref<number> = ref(0)
  /** Highest offset the backend serves, or `null` while it has not said. */
  readonly maxOffset: Ref<number | null> = ref(null)
  /** The kind of fetch currently in flight, or `'idle'`. */
  readonly fetchState: Ref<FetchState> = ref('idle')
  readonly hasLoaded: Ref<boolean> = ref(false)
  readonly loadFailed: Ref<boolean> = ref(false)
  readonly sortState: Ref<SortingState> = ref<SortingState>([])
  /** Sort the listing starts with and returns to once the user clears theirs. */
  private readonly defaultSort: SortingState
  readonly searchQuery: Ref<string> = ref('')
  /**
   * `searchQuery` updates on every key stroke; this only changes when a search is actually
   * submitted (Enter, a quick filter, or a reset). `fetchBatch` reads this, not `searchQuery`,
   * so a background poll firing mid-keystroke can never narrow the listing to unsubmitted text.
   */
  readonly appliedSearchQuery: Ref<string> = ref('')
  /** The applied query the most recently completed fetch actually used. */
  readonly committedSearchQuery: Ref<string> = ref('')
  /**
   * A row to bring into view, cleared by the table once it has scrolled. Carries
   * the row itself rather than a key: the table is the only place that knows how
   * a row is keyed, and a row it does not currently list cannot be scrolled to
   * at all.
   */
  readonly rowToReveal: Ref<T | null> = ref(null) as Ref<T | null>
  readonly filterState: Ref<FilterNode | undefined> = ref(undefined)
  /**
   * Whether {@link updateFilters} ran since the page loaded, even if it left the filters as they
   * were: a change, reset or quick filter. A search does not count.
   */
  readonly filtersUpdatedSinceLoad: Ref<boolean> = ref(false)
  /** The table's row-narrowing state - filter plus applied search - for a URL sync to watch. */
  readonly filterUrlState: ComputedRef<FilterUrlState>

  readonly toggleableColumns: ToggleableColumn[]
  protected readonly hideableColumnIds: string[]
  readonly columnVisibility: Ref<VisibilityState>
  private readonly storedColumnVisibility: Ref<VisibilityState>
  readonly defaultColumnVisibility: VisibilityState
  /** The table's non-filter display state, for a URL sync to watch. */
  readonly tableState: ComputedRef<TableState>

  /** Owns all filter state: quick-filters and active conditions. */
  readonly filters: FilterStore
  /** Column filter state derived from {@link filters}, for binding to the table. */
  readonly tableColumnFilters: ComputedRef<ColumnFiltersState>
  /** The columns whose funnel filters the listing. */
  readonly filteredColumnIds: ComputedRef<Set<string>>
  /**
   * The filtered columns that are hidden. A column filter narrows the rows whether its column is
   * shown or not; hidden, nothing in the table points at it.
   */
  readonly hiddenFilteredColumnIds: ComputedRef<Set<string>>
  /** Apply a table column-filter change back into {@link filters}. */
  readonly onColumnFiltersUpdate: (next: ColumnFiltersState) => void

  readonly pollIntervalSeconds: number
  readonly secondsRemaining: Ref<number>
  readonly manualPaused: Ref<boolean> = ref(false)
  private readonly autoPauseCount: Ref<number> = ref(0)
  readonly paused: ComputedRef<boolean> = computed(
    () => this.manualPaused.value || this.autoPauseCount.value > 0
  )

  /** 1-based position of the first visible row, or 0 when nothing matched. */
  readonly pageFirst: ComputedRef<number> = computed(() =>
    this.items.value.length === 0 ? 0 : this.offset.value + 1
  )
  /** 1-based position of the last visible row, or 0 when nothing matched. */
  readonly pageLast: ComputedRef<number> = computed(
    () => this.offset.value + this.items.value.length
  )
  readonly hasPreviousPage: ComputedRef<boolean> = computed(() => this.offset.value > 0)
  readonly hasNextPage: ComputedRef<boolean> = computed(() => {
    const next = this.offset.value + this.pageSize
    return (
      next < this.matched.value && (this.maxOffset.value === null || next <= this.maxOffset.value)
    )
  })

  /**
   * Rows per page. An unbounded listing has no page size of its own, so it
   * steps by however many rows came back - which keeps `nextPage()` honest even
   * though such a listing never offers paging in practice.
   */
  private get pageSize(): number {
    return this.requestedLimit.value ?? this.items.value.length
  }

  private initialFetchTimer: ReturnType<typeof setTimeout> | null = null
  private refreshTimer: ReturnType<typeof setTimeout> | null = null
  private tickTimer: ReturnType<typeof setInterval> | null = null
  private stopFilterWatch: WatchStopHandle | null = null
  private currentAbort: AbortController | null = null
  /** Whether the initial fetch or a delayed refresh is still waiting for its timer. */
  private readonly fetchScheduled: Ref<boolean> = ref(false)

  constructor(
    serviceId: string,
    shortCutService: KeyShortcutService,
    options: MonitoringServiceOptions<T> = {}
  ) {
    super(serviceId, shortCutService)
    const {
      pollIntervalMs = POLL_INTERVAL_MS,
      quickFilters = [],
      columns = [],
      limitTiers = [],
      mayRemoveLimit = false,
      tableStateSchema,
      columnStorageKey,
      initialState,
      initialFilterState,
      showFilteredColumns = false
    } = options

    if (tableStateSchema === undefined) {
      this.toggleableColumns = buildToggleableColumns(columns)
      this.hideableColumnIds = this.toggleableColumns.map(({ id }) => id)
      this.defaultColumnVisibility = computeDefaultVisibility(columns)
    } else {
      // `columns` still describes every column, so this only borrows its labels - not
      // its notion of what's hideable or hidden by default, which the schema now owns.
      // `untranslated(id)` is unreachable as long as `columns` is the same array
      // `tableStateSchema` was built from; it exists so a schema/columns mismatch
      // degrades to a raw id instead of crashing.
      const labelById = new Map(buildToggleableColumns(columns).map(({ id, label }) => [id, label]))
      this.hideableColumnIds = tableStateSchema.hideable
      this.toggleableColumns = this.hideableColumnIds.map((id) => ({
        id,
        label: labelById.get(id) ?? untranslated(id)
      }))
      this.defaultColumnVisibility = tableStateSchema.defaultVisibility
    }
    const defaultVisibility = { ...this.defaultColumnVisibility }
    const urlVisibility =
      initialState?.cols === undefined
        ? undefined
        : visibilityFromColumnIds(initialState.cols, this.hideableColumnIds)
    // Only the user's own picks are stored, so the selection outlives the tab it was made in. A
    // URL's columns, and those a click on a value sets, are shown without overwriting it.
    this.storedColumnVisibility =
      columnStorageKey === undefined
        ? ref(defaultVisibility)
        : usePersistentRef(columnStorageKey, defaultVisibility, (stored) =>
            sanitizeVisibility(stored, this.toggleableColumns, defaultVisibility)
          )
    this.columnVisibility = ref(urlVisibility ?? { ...this.storedColumnVisibility.value })

    this.offeredLimits =
      tableStateSchema?.offeredLimits ?? buildOfferedLimits(limitTiers, mayRemoveLimit)
    this.requestedLimit = ref(this.offeredLimits[0] ?? DEFAULT_BATCH_SIZE)
    if (initialState?.limit !== undefined) {
      this.applyLimit(initialState.limit)
    }

    this.defaultSort = tableStateSchema?.defaultSort ?? []
    this.sortState.value = initialState?.sort ?? [...this.defaultSort]

    this.tableState = computed(() => ({
      cols: columnIdsFromVisibility(this.columnVisibility.value, this.hideableColumnIds),
      sort: this.sortState.value,
      limit: this.requestedLimit.value
    }))

    if (initialFilterState?.search !== undefined) {
      this.searchQuery.value = initialFilterState.search
      this.appliedSearchQuery.value = initialFilterState.search
    }

    this.filters = new FilterStore(quickFilters, this.searchQuery, initialFilterState?.filter)
    this.filterState.value = initialFilterState?.filter
    this.filterUrlState = computed(() => ({
      filter: this.filterState.value,
      search: this.appliedSearchQuery.value
    }))

    const bridge = useColumnFilterBridge(columns, this.filters)
    this.tableColumnFilters = bridge.tableColumnFilters
    this.filteredColumnIds = computed(
      () => new Set(this.tableColumnFilters.value.map((filter) => filter.id))
    )
    this.hiddenFilteredColumnIds = computed(
      () =>
        new Set(
          [...this.filteredColumnIds.value].filter(
            (id) => this.columnVisibility.value[id] === false
          )
        )
    )
    if (showFilteredColumns) {
      for (const id of [...this.hiddenFilteredColumnIds.value]) {
        this.columnVisibility.value[id] = true
      }
    }
    this.onColumnFiltersUpdate = bridge.onColumnFiltersUpdate
    this.stopFilterWatch = watch(this.filters.filterNode, (node) => {
      this.updateFilters(node)
    })

    this.pollIntervalSeconds = Math.max(1, Math.round(pollIntervalMs / 1000))
    this.secondsRemaining = ref(this.pollIntervalSeconds)
    this.initShortCuts()
    this.initialFetchTimer = setTimeout(() => {
      this.initialFetchTimer = null
      void this.fetch()
      this.syncFetchScheduled()
    }, 0)
    this.syncFetchScheduled()
    this.tickTimer = setInterval(() => {
      this.tick()
    }, 1000)
  }

  private tick(): void {
    if (this.paused.value) {
      return
    }
    if (this.secondsRemaining.value <= 1) {
      // A hidden tab keeps the poll due and fires it on the first tick after it is shown again.
      if (!document.hidden) {
        void this.fetch('background')
      }
    } else {
      this.secondsRemaining.value -= 1
    }
  }

  togglePause(): void {
    this.manualPaused.value = !this.manualPaused.value
  }

  beginAutoPause(): void {
    this.autoPauseCount.value += 1
  }

  endAutoPause(): void {
    this.autoPauseCount.value = Math.max(0, this.autoPauseCount.value - 1)
  }

  protected abstract fetchBatch(signal: AbortSignal): Promise<PagedResponse<T>>

  private syncFetchScheduled(): void {
    this.fetchScheduled.value = this.initialFetchTimer !== null || this.refreshTimer !== null
  }

  /**
   * Resolves once no fetch is in flight or scheduled, so the rows match the current query and
   * columns, including what a delayed refresh after an action is still to pick up.
   */
  async settled(): Promise<void> {
    const isSettled = (): boolean => this.fetchState.value === 'idle' && !this.fetchScheduled.value
    if (isSettled()) {
      return
    }
    await new Promise<void>((resolve) => {
      const stop = watch(isSettled, (done) => {
        if (done) {
          stop()
          resolve()
        }
      })
    })
  }

  /** The rows of the current query once {@link settled}; throws when they could not be loaded. */
  protected async loadedItems(): Promise<T[]> {
    await this.settled()
    if (this.loadFailed.value) {
      throw new RowsNotLoadedError()
    }
    return this.items.value
  }

  onFocusSearch(callback: () => void): void {
    this.pushCallBack('focus-search', callback)
  }

  private focusSearch(): void {
    this.dispatchCallback('focus-search')
  }

  private initShortCuts(): void {
    const { _t } = usei18n()
    this.registerShortCut(
      {
        key: ['/'],
        preventDefault: true,
        scope: _t('Search'),
        description: _t('Search this page')
      },
      () => this.focusSearch()
    )
    this.enableShortCuts()
  }

  updateSort(sortState: SortingState): void {
    this.sortState.value = sortState.length === 0 ? [...this.defaultSort] : sortState
    this.offset.value = 0
    void this.fetch()
  }

  updateSearch(searchQuery: string): void {
    this.searchQuery.value = searchQuery
    this.appliedSearchQuery.value = searchQuery
    this.offset.value = 0
    void this.fetch()
  }

  /**
   * Hiding a shown column whose funnel filters the listing would leave that filter narrowing the
   * rows with nothing on screen pointing at it, so such a column is kept shown. A column that is
   * already hidden stays hidden, or a filter set elsewhere could never be got rid of.
   */
  withFilteredColumnsShown(visibility: VisibilityState): VisibilityState {
    const guarded = { ...visibility }
    for (const { id } of this.toggleableColumns) {
      if (this.filteredColumnIds.value.has(id) && this.columnVisibility.value[id] !== false) {
        guarded[id] = true
      }
    }
    return guarded
  }

  updateColumnVisibility(visibility: VisibilityState): void {
    const guarded = this.withFilteredColumnsShown(visibility)
    const isHidden = (state: VisibilityState, id: string): boolean => state[id] === false
    const toggled = this.toggleableColumns.some(
      ({ id }) => isHidden(this.columnVisibility.value, id) !== isHidden(guarded, id)
    )
    const revealed = this.toggleableColumns.some(
      ({ id }) => isHidden(this.columnVisibility.value, id) && !isHidden(guarded, id)
    )
    this.columnVisibility.value = guarded
    this.storedColumnVisibility.value = { ...guarded }
    if (revealed || (toggled && this.appliedSearchQuery.value !== '')) {
      void this.fetch()
    }
  }

  resetColumnVisibility(): void {
    this.updateColumnVisibility({ ...this.defaultColumnVisibility })
  }

  updateFilters(node: FilterNode | undefined): void {
    this.filterState.value = node
    this.filtersUpdatedSinceLoad.value = true
    this.offset.value = 0
    void this.fetch()
  }

  /**
   * Jump to an offset into the matched rows. Narrowing or resizing invalidates
   * the current page, so search, sort, filter and limit changes reset it to 0.
   */
  setOffset(value: number): void {
    const next = Math.max(0, value)
    if (next === this.offset.value) {
      return
    }
    this.offset.value = next
    void this.fetch()
  }

  nextPage(): void {
    if (this.hasNextPage.value) {
      this.setOffset(this.offset.value + this.pageSize)
    }
  }

  previousPage(): void {
    if (this.hasPreviousPage.value) {
      this.setOffset(this.offset.value - this.pageSize)
    }
  }

  /**
   * Set {@link requestedLimit}, applying the "unlimited pauses auto-refresh,
   * a bounded value resumes it" coupling. Does not reset {@link offset} or
   * trigger a fetch - callers representing a user action do that themselves.
   */
  private applyLimit(value: RequestedLimit): void {
    const wasUnlimited = this.requestedLimit.value === null
    this.requestedLimit.value = value
    if (value === null) {
      this.manualPaused.value = true
    } else if (wasUnlimited) {
      this.manualPaused.value = false
    }
  }

  setRequestedLimit(value: RequestedLimit): void {
    if (value === this.requestedLimit.value) {
      return
    }
    this.applyLimit(value)
    this.offset.value = 0
    void this.fetch()
  }

  retry(): void {
    void this.fetch()
  }

  refresh(delayMs = 0): void {
    if (this.refreshTimer !== null) {
      clearTimeout(this.refreshTimer)
      this.refreshTimer = null
    }
    if (delayMs <= 0) {
      void this.fetch('background')
      this.syncFetchScheduled()
      return
    }
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null
      void this.fetch('background')
      this.syncFetchScheduled()
    }, delayMs)
    this.syncFetchScheduled()
  }

  /**
   * Activate a quick-filter: apply its preset filter and, if it declares one,
   * its search query.
   */
  activateQuickFilter(quickFilter: QuickFilter): void {
    if (quickFilter.searchQuery !== undefined) {
      this.searchQuery.value = quickFilter.searchQuery
      this.appliedSearchQuery.value = quickFilter.searchQuery
    }
    this.filters.activateQuickFilter(quickFilter)
    // Refresh explicitly: a quick filter may only change the search query, leaving the
    // filter node unchanged so the filterNode watcher would not fire.
    this.updateFilters(quickFilter.filter)
  }

  /**
   * Narrow the listing to `condition` alone. Whatever filter and search were set before go, and
   * the columns go back to their defaults plus the one filtered on, so the result shows what it
   * was narrowed by. The user's stored column selection stays as it is.
   */
  showOnly(condition: ColumnCondition): void {
    this.clearSearch()
    this.columnVisibility.value = { ...this.defaultColumnVisibility, [condition.field]: true }
    // A fresh node always fires the filter watcher, which fetches; no second fetch here.
    this.filters.setQueryNode({ ...condition })
  }

  deactivateQuickFilter(quickFilter: QuickFilter): void {
    this.filters.deactivateQuickFilter(quickFilter)
  }

  /** Asks the table to scroll `row` into view. */
  revealRow(row: T): void {
    this.rowToReveal.value = row
  }

  /**
   * Clears the search box and what the next fetch will send with it. Does not
   * fetch: the caller owns when that happens, because a view resetting its
   * filters alongside this one only wants a single request.
   */
  clearSearch(): void {
    this.searchQuery.value = ''
    this.appliedSearchQuery.value = ''
  }

  clearAllFilters(): void {
    this.clearSearch()
    this.filters.clearAllFilters()
    this.updateFilters(undefined)
  }

  stopPolling(): void {
    if (this.stopFilterWatch !== null) {
      this.stopFilterWatch()
      this.stopFilterWatch = null
    }
    if (this.initialFetchTimer !== null) {
      clearTimeout(this.initialFetchTimer)
      this.initialFetchTimer = null
    }
    if (this.refreshTimer !== null) {
      clearTimeout(this.refreshTimer)
      this.refreshTimer = null
    }
    if (this.tickTimer !== null) {
      clearInterval(this.tickTimer)
      this.tickTimer = null
    }
    this.syncFetchScheduled()
    if (this.currentAbort !== null) {
      this.currentAbort.abort()
      this.currentAbort = null
    }
  }

  /**
   * A fetch that was in flight or scheduled never completes once the service is gone, so the
   * load counts as failed and anyone waiting in {@link settled} is released.
   */
  destruct(): void {
    const interrupted = this.fetchState.value !== 'idle' || this.fetchScheduled.value
    this.stopPolling()
    if (interrupted) {
      this.loadFailed.value = true
      this.fetchState.value = 'idle'
    }
    this.disableShortCuts()
    this.removeCallbacks()
  }

  /**
   * Protected rather than private: a subclass with query dimensions of its own
   * (the flow explorer's visual-filter context, for one) needs to trigger the
   * same foreground refetch that a search or sort change does.
   */
  protected async fetch(kind: FetchKind = 'foreground'): Promise<void> {
    if (kind === 'background' && this.fetchState.value !== 'idle') {
      return
    }
    this.currentAbort?.abort()
    const abort = new AbortController()
    this.currentAbort = abort

    this.secondsRemaining.value = this.pollIntervalSeconds
    this.fetchState.value = kind
    if (kind === 'foreground') {
      this.loadFailed.value = false
    }
    const searchQueryForFetch = this.appliedSearchQuery.value
    try {
      const response = await this.fetchBatch(abort.signal)
      if (this.currentAbort !== abort) {
        return
      }
      this.items.value = response.items
      this.matched.value = response.meta.matched
      this.total.value = response.meta.total
      this.unreachableSites.value = response.meta.unreachable_sites ?? []
      this.unsupportedSites.value = response.meta.unsupported_sites ?? []
      // A paging backend reports which page it actually served; trust it over the
      // requested offset, which it may have clamped.
      if (response.meta.offset !== undefined) {
        this.offset.value = response.meta.offset
      }
      if (response.meta.maxOffset !== undefined) {
        this.maxOffset.value = response.meta.maxOffset
      }
      this.committedSearchQuery.value = searchQueryForFetch
      this.loadFailed.value = false
    } catch (error: unknown) {
      if (this.currentAbort !== abort) {
        return
      }
      this.loadFailed.value = true
      console.error('MonitoringService: fetchBatch failed', error)
    } finally {
      if (this.currentAbort === abort) {
        this.currentAbort = null
        this.fetchState.value = 'idle'
        this.hasLoaded.value = true
      }
    }
  }
}
