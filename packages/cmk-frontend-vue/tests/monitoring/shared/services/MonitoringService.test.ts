/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { ColumnDef, SortingState } from '@tanstack/vue-table'
import type { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import type { FilterNode } from '@/monitoring/shared/api/types'
import { POLL_INTERVAL_MS } from '@/monitoring/shared/constants'
import {
  type ColumnCondition,
  MonitoringService,
  type MonitoringServiceOptions,
  type PagedResponse,
  buildColumnStorageKey,
  buildDisplayOptionsStorageKey,
  sanitizeDisplayOptions
} from '@/monitoring/shared/services/MonitoringService'
import type { TableStateSchema } from '@/monitoring/shared/tableState/types'

import { makeKeyShortcutService, makeResponse } from './testHelpers'

interface TestItem {
  id: string
  value: number
}

class TestService extends MonitoringService<TestItem> {
  constructor(
    public readonly fetchBatchMock: (signal: AbortSignal) => Promise<PagedResponse<TestItem>>,
    options: MonitoringServiceOptions<TestItem> = {},
    shortCutService: KeyShortcutService = makeKeyShortcutService(),
    serviceId: string = 'test-service'
  ) {
    super(serviceId, shortCutService, options)
  }

  protected fetchBatch(signal: AbortSignal): Promise<PagedResponse<TestItem>> {
    return this.fetchBatchMock(signal)
  }
}

describe('MonitoringService', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('initializes with empty state before the first fetch fires', () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    expect(service.items.value).toEqual([])
    expect(service.matched.value).toBe(0)
    expect(service.total.value).toBe(0)
    expect(service.fetchState.value).toBe('idle')
    expect(fetchBatch).not.toHaveBeenCalled()

    service.stopPolling()
  })

  it('fetches once on construction and populates items/counts', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([{ id: 'a', value: 1 }], 42, 100))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)

    expect(fetchBatch).toHaveBeenCalledTimes(1)
    expect(service.items.value).toEqual([{ id: 'a', value: 1 }])
    expect(service.matched.value).toBe(42)
    expect(service.total.value).toBe(100)
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('flips hasLoaded once the first fetch settles', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([{ id: 'a', value: 1 }], 1, 10))
    const service = new TestService(fetchBatch)

    expect(service.hasLoaded.value).toBe(false)
    await vi.advanceTimersByTimeAsync(0)
    expect(service.hasLoaded.value).toBe(true)

    service.stopPolling()
  })

  it('flips hasLoaded even when the first fetch rejects', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi.fn().mockRejectedValue(new Error('boom'))
    const service = new TestService(fetchBatch)

    expect(service.hasLoaded.value).toBe(false)
    await vi.advanceTimersByTimeAsync(0)
    expect(service.hasLoaded.value).toBe(true)

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('reports a failed fetch instead of passing it off as an empty result', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi.fn().mockRejectedValue(new Error('boom'))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)

    expect(service.loadFailed.value).toBe(true)

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('drops the failure report once a retry brings rows back', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi
      .fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue(makeResponse([{ id: 'a', value: 1 }], 1, 1))
    const service = new TestService(fetchBatch)
    await vi.advanceTimersByTimeAsync(0)

    service.retry()
    await vi.advanceTimersByTimeAsync(0)

    expect(service.loadFailed.value).toBe(false)

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('stays in a non-idle fetch state while a fetch is in flight', async () => {
    const pending = new Promise<PagedResponse<TestItem>>(() => {})
    const fetchBatch = vi.fn().mockReturnValue(pending)
    const service = new TestService(fetchBatch)

    expect(service.fetchState.value).toBe('idle')
    await vi.advanceTimersByTimeAsync(0)
    expect(service.fetchState.value).not.toBe('idle')
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.stopPolling()
  })

  it('polls at POLL_INTERVAL_MS and replaces items on each tick', async () => {
    const fetchBatch = vi
      .fn()
      .mockResolvedValueOnce(makeResponse([{ id: 'a', value: 1 }], 1, 10))
      .mockResolvedValueOnce(makeResponse([{ id: 'b', value: 2 }], 1, 10))
      .mockResolvedValueOnce(makeResponse([{ id: 'c', value: 3 }], 1, 10))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(service.items.value).toEqual([{ id: 'a', value: 1 }])

    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    expect(service.items.value).toEqual([{ id: 'b', value: 2 }])

    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchBatch).toHaveBeenCalledTimes(3)
    expect(service.items.value).toEqual([{ id: 'c', value: 3 }])

    service.stopPolling()
  })

  it('holds a due poll while the tab is hidden and fires it once the tab is shown', async () => {
    let hidden = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([{ id: 'a', value: 1 }], 1, 10))
    const service = new TestService(fetchBatch)
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    hidden = true
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    hidden = false
    await vi.advanceTimersByTimeAsync(1000)
    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.stopPolling()
  })

  it('honors a custom poll interval passed to the constructor', async () => {
    const customInterval = 5_000
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, { pollIntervalMs: customInterval })

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(customInterval)
    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.stopPolling()
  })

  it('cancels the initial fetch when stopPolling() runs before it fires', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    service.stopPolling()
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2)

    expect(fetchBatch).not.toHaveBeenCalled()
    expect(service.fetchState.value).toBe('idle')
  })

  it('does not report an aborted fetch as failed when stopPolling() runs', async () => {
    const fetchBatch = vi.fn().mockReturnValue(new Promise(() => {}))
    const service = new TestService(fetchBatch)
    await vi.advanceTimersByTimeAsync(0)

    service.stopPolling()

    expect(service.loadFailed.value).toBe(false)
  })

  it('stops polling after stopPolling()', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.stopPolling()
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5)

    expect(fetchBatch).toHaveBeenCalledTimes(1)
  })

  it('keeps polling after a fetch rejects', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi
      .fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue(makeResponse([{ id: 'a', value: 1 }], 1, 1))
    const service = new TestService(fetchBatch)
    await vi.advanceTimersByTimeAsync(0)

    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)

    expect(service.items.value).toEqual([{ id: 'a', value: 1 }])

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('skips a poll tick while a fetch is in flight', async () => {
    let resolveFirst: (value: PagedResponse<TestItem>) => void = () => {}
    const firstFetch = new Promise<PagedResponse<TestItem>>((resolve) => {
      resolveFirst = resolve
    })
    const fetchBatch = vi
      .fn()
      .mockReturnValueOnce(firstFetch)
      .mockResolvedValue(makeResponse([{ id: 'b', value: 2 }], 1, 10))

    const service = new TestService(fetchBatch)

    // Kick off the first fetch and leave it pending.
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    expect(service.fetchState.value).not.toBe('idle')

    // Poll interval elapses — second call must be skipped because a fetch is in flight.
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    // Resolve the in-flight fetch; the fetch state returns to idle.
    resolveFirst(makeResponse([{ id: 'a', value: 1 }], 1, 10))
    await vi.advanceTimersByTimeAsync(0)
    expect(service.items.value).toEqual([{ id: 'a', value: 1 }])
    expect(service.fetchState.value).toBe('idle')

    // Next poll tick fires normally.
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    expect(service.items.value).toEqual([{ id: 'b', value: 2 }])

    service.stopPolling()
  })

  it('aborts an in-flight fetch when a new foreground fetch is triggered', async () => {
    const signals: AbortSignal[] = []
    const fetchBatch = vi
      .fn()
      .mockImplementationOnce((signal: AbortSignal) => {
        signals.push(signal)
        return new Promise<PagedResponse<TestItem>>(() => {})
      })
      .mockImplementationOnce((signal: AbortSignal) => {
        signals.push(signal)
        return makeResponse([{ id: 'b', value: 2 }], 1, 10)
      })
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    expect(signals[0]!.aborted).toBe(false)

    service.updateSearch('db')
    await vi.advanceTimersByTimeAsync(0)

    expect(signals[0]!.aborted).toBe(true)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    expect(service.items.value).toEqual([{ id: 'b', value: 2 }])
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('ignores the result of an aborted fetch and keeps the newer one', async () => {
    let resolveFirst: (value: PagedResponse<TestItem>) => void = () => {}
    const fetchBatch = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<PagedResponse<TestItem>>((resolve) => {
            resolveFirst = resolve
          })
      )
      .mockImplementationOnce(() => makeResponse([{ id: 'new', value: 2 }], 1, 10))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    service.updateSearch('db')
    await vi.advanceTimersByTimeAsync(0)
    expect(service.items.value).toEqual([{ id: 'new', value: 2 }])

    resolveFirst(makeResponse([{ id: 'stale', value: 1 }], 9, 9))
    await vi.advanceTimersByTimeAsync(0)

    expect(service.items.value).toEqual([{ id: 'new', value: 2 }])
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('swallows an aborted fetch rejection without logging an error', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi
      .fn()
      .mockImplementationOnce(
        (signal: AbortSignal) =>
          new Promise<PagedResponse<TestItem>>((_resolve, reject) => {
            signal.addEventListener('abort', () => {
              reject(new DOMException('Aborted', 'AbortError'))
            })
          })
      )
      .mockImplementationOnce(() => makeResponse([{ id: 'b', value: 2 }], 1, 10))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    service.updateSearch('db')
    await vi.advanceTimersByTimeAsync(0)

    expect(service.items.value).toEqual([{ id: 'b', value: 2 }])
    expect(service.fetchState.value).toBe('idle')
    expect(consoleErrorSpy).not.toHaveBeenCalled()

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('returns to idle and logs when fetchBatch rejects', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const fetchBatch = vi.fn().mockRejectedValue(new Error('boom'))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)

    expect(service.fetchState.value).toBe('idle')
    expect(service.items.value).toEqual([])
    expect(service.total.value).toBe(0)
    expect(service.matched.value).toBe(0)
    expect(consoleErrorSpy).toHaveBeenCalled()

    service.stopPolling()
    consoleErrorSpy.mockRestore()
  })

  it('updateSort triggers an immediate refresh', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.updateSort([{ id: 'name', desc: false }] satisfies SortingState)
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.stopPolling()
  })

  it('updateSearch stores the query and triggers an immediate refresh', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    expect(service.searchQuery.value).toBe('')

    service.updateSearch('db')
    await vi.advanceTimersByTimeAsync(0)

    expect(service.searchQuery.value).toBe('db')
    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.stopPolling()
  })

  it('refresh() triggers a silent background re-fetch', async () => {
    let resolveRefresh: (value: PagedResponse<TestItem>) => void = () => {}
    const fetchBatch = vi
      .fn()
      .mockResolvedValueOnce(makeResponse([], 0, 0))
      .mockReturnValueOnce(
        new Promise<PagedResponse<TestItem>>((resolve) => {
          resolveRefresh = resolve
        })
      )
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.refresh()
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    expect(service.fetchState.value).toBe('background')

    resolveRefresh(makeResponse([{ id: 'a', value: 1 }], 1, 1))
    await vi.advanceTimersByTimeAsync(0)
    expect(service.items.value).toEqual([{ id: 'a', value: 1 }])
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('refresh(delayMs) defers the background re-fetch until the delay elapses', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.refresh(1000)
    await vi.advanceTimersByTimeAsync(999)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(1)
    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.stopPolling()
  })

  it('stopPolling() cancels a pending delayed refresh', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    service.refresh(1000)
    service.stopPolling()
    await vi.advanceTimersByTimeAsync(1000)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
  })

  it('only updates committedSearchQuery once the triggered fetch resolves', async () => {
    let resolveFetch: (value: PagedResponse<TestItem>) => void = () => {}
    const fetchBatch = vi
      .fn()
      .mockResolvedValueOnce(makeResponse([], 0, 0))
      .mockImplementationOnce(
        () =>
          new Promise<PagedResponse<TestItem>>((resolve) => {
            resolveFetch = resolve
          })
      )
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(service.committedSearchQuery.value).toBe('')

    // Mirrors the live v-model binding: typing updates searchQuery before the fetch settles.
    service.updateSearch('db')
    expect(service.searchQuery.value).toBe('db')
    expect(service.committedSearchQuery.value).toBe('')

    resolveFetch(makeResponse([], 3, 10))
    await vi.advanceTimersByTimeAsync(0)

    expect(service.committedSearchQuery.value).toBe('db')

    service.stopPolling()
  })

  it('enters the foreground fetch state for a search/sort/filter fetch and returns to idle after', async () => {
    let resolveReload: (value: PagedResponse<TestItem>) => void = () => {}
    const reloadFetch = new Promise<PagedResponse<TestItem>>((resolve) => {
      resolveReload = resolve
    })
    const fetchBatch = vi
      .fn()
      .mockResolvedValueOnce(makeResponse([], 0, 0))
      .mockReturnValueOnce(reloadFetch)
    const service = new TestService(fetchBatch)

    // Initial fetch settles back to idle.
    await vi.advanceTimersByTimeAsync(0)
    expect(service.fetchState.value).toBe('idle')

    // A user-initiated search shows the skeleton via the foreground state.
    service.updateSearch('db')
    await vi.advanceTimersByTimeAsync(0)
    expect(service.fetchState.value).toBe('foreground')

    resolveReload(makeResponse([{ id: 'a', value: 1 }], 1, 1))
    await vi.advanceTimersByTimeAsync(0)
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('enters the background fetch state for a refresh-timer poll', async () => {
    let resolvePoll: (value: PagedResponse<TestItem>) => void = () => {}
    const pollFetch = new Promise<PagedResponse<TestItem>>((resolve) => {
      resolvePoll = resolve
    })
    const fetchBatch = vi
      .fn()
      .mockResolvedValueOnce(makeResponse([], 0, 0))
      .mockReturnValueOnce(pollFetch)
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)

    // Drive the refresh timer to trigger a poll; it must stay in the background state.
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    expect(service.fetchState.value).toBe('background')

    resolvePoll(makeResponse([{ id: 'b', value: 2 }], 1, 1))
    await vi.advanceTimersByTimeAsync(0)
    expect(service.fetchState.value).toBe('idle')

    service.stopPolling()
  })

  it('dispatches the registered focus-search callback when the shortcut fires', () => {
    let shortcutCallback: (() => void) | undefined
    const shortCutService = {
      on: vi.fn((_shortcut: unknown, cb: () => void) => {
        shortcutCallback = cb
        return 'shortcut-id'
      }),
      remove: vi.fn()
    } as unknown as KeyShortcutService
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, undefined, shortCutService, 'focus-dispatch')

    const onFocus = vi.fn()
    service.onFocusSearch(onFocus)
    shortcutCallback?.()

    expect(onFocus).toHaveBeenCalledTimes(1)

    service.stopPolling()
  })

  it('activating a chip updates filterState and triggers a refresh', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        {
          label: 'Down',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    expect(service.filterState.value).toBeUndefined()

    const chip = service.filters.quickFilters[0]!
    service.filters.activateQuickFilter(chip)
    await vi.advanceTimersByTimeAsync(0)

    expect(service.filterState.value).toStrictEqual(chip.filter)
    expect(fetchBatch).toHaveBeenCalledTimes(2)

    service.filters.deactivateQuickFilter(chip)
    await vi.advanceTimersByTimeAsync(0)

    expect(service.filterState.value).toBeUndefined()
    expect(fetchBatch).toHaveBeenCalledTimes(3)

    service.stopPolling()
  })

  it('a chip with an empty filter and search query shows all results', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        { label: 'All', searchQuery: '' },
        {
          label: 'Down',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)

    const allChip = service.filters.quickFilters[0]!
    const downChip = service.filters.quickFilters[1]!
    // No filters and no search query yet, so the "All" chip is active.
    expect(allChip.isActive.value).toBe(true)

    // Apply both a quick filter and a search query.
    service.activateQuickFilter(downChip)
    service.updateSearch('web')
    await vi.advanceTimersByTimeAsync(0)
    expect(service.filterState.value).toStrictEqual(downChip.filter)
    expect(service.searchQuery.value).toBe('web')
    expect(allChip.isActive.value).toBe(false)

    // Activating the "All" chip clears the filter and the search query, and refreshes.
    const callsBefore = fetchBatch.mock.calls.length
    service.activateQuickFilter(allChip)
    await vi.advanceTimersByTimeAsync(0)
    expect(service.filterState.value).toBeUndefined()
    expect(service.searchQuery.value).toBe('')
    expect(allChip.isActive.value).toBe(true)
    expect(fetchBatch.mock.calls.length).toBeGreaterThan(callsBefore)

    service.stopPolling()
  })

  it('a chip leaves the search query untouched when it declares no searchQuery', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        {
          label: 'Down',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)

    service.updateSearch('web')
    service.activateQuickFilter(service.filters.quickFilters[0]!)
    await vi.advanceTimersByTimeAsync(0)

    expect(service.searchQuery.value).toBe('web')

    service.stopPolling()
  })

  it('clearAllFilters drops the search query along with the conditions', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        {
          label: 'Down',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)

    service.updateSearch('web')
    service.activateQuickFilter(service.filters.quickFilters[0]!)
    await vi.advanceTimersByTimeAsync(0)

    service.clearAllFilters()
    await vi.advanceTimersByTimeAsync(0)

    expect(service.searchQuery.value).toBe('')
    expect(service.committedSearchQuery.value).toBe('')
    expect(service.filterState.value).toBeUndefined()

    service.stopPolling()
  })

  it('clearAllFilters refetches when only the search query was set', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)

    service.updateSearch('web')
    await vi.advanceTimersByTimeAsync(0)
    const callsBeforeClear = fetchBatch.mock.calls.length

    service.clearAllFilters()
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchBatch.mock.calls.length).toBeGreaterThan(callsBeforeClear)
    expect(service.committedSearchQuery.value).toBe('')

    service.stopPolling()
  })

  it('clearSearch drops what the next fetch would send, without fetching itself', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch)

    await vi.advanceTimersByTimeAsync(0)

    service.updateSearch('web')
    await vi.advanceTimersByTimeAsync(0)
    const callsBeforeClear = fetchBatch.mock.calls.length

    service.clearSearch()
    await vi.advanceTimersByTimeAsync(0)

    expect(service.searchQuery.value).toBe('')
    expect(service.appliedSearchQuery.value).toBe('')
    expect(fetchBatch.mock.calls.length).toBe(callsBeforeClear)

    service.stopPolling()
  })

  it('destruct() removes the focus-search callback so it is no longer dispatched', () => {
    let shortcutCallback: (() => void) | undefined
    const shortCutService = {
      on: vi.fn((_shortcut: unknown, cb: () => void) => {
        shortcutCallback = cb
        return 'shortcut-id'
      }),
      remove: vi.fn()
    } as unknown as KeyShortcutService
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, undefined, shortCutService, 'focus-destruct')

    const onFocus = vi.fn()
    service.onFocusSearch(onFocus)
    service.destruct()
    shortcutCallback?.()

    expect(onFocus).not.toHaveBeenCalled()
  })

  it('re-activates a chip when the filter is rebuilt to a structurally equal value', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        {
          label: 'Unacknowledged',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)
    const chip = service.filters.quickFilters[0]!

    service.filters.activateQuickFilter(chip)
    expect(chip.isActive.value).toBe(true)

    // Edit away from the preset via the column-filter path: a fresh node object.
    service.filters.setColumnFilters(
      new Map([
        ['acknowledged', { type: 'condition', field: 'acknowledged', op: 'eq', value: true }]
      ])
    )
    expect(chip.isActive.value).toBe(false)

    // Rebuild the same filter as the preset: a different object, but equal value.
    service.filters.setColumnFilters(
      new Map([
        ['acknowledged', { type: 'condition', field: 'acknowledged', op: 'eq', value: false }]
      ])
    )
    expect(service.filterState.value).not.toBe(chip.filter)
    expect(chip.isActive.value).toBe(true)

    service.stopPolling()
  })

  it('stops reacting to filter changes after stopPolling()', async () => {
    const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
    const service = new TestService(fetchBatch, {
      quickFilters: [
        {
          label: 'Down',
          filter: { type: 'condition', field: 'acknowledged', op: 'eq', value: false }
        }
      ]
    })

    await vi.advanceTimersByTimeAsync(0)
    service.stopPolling()

    service.filters.activateQuickFilter(service.filters.quickFilters[0]!)
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchBatch).toHaveBeenCalledTimes(1)
  })

  describe('column visibility', () => {
    it('hides columns flagged meta.hidden by default and leaves the rest visible', () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [
          { id: 'select', header: '', meta: { selectColumn: true } },
          { accessorKey: 'value', header: 'Value' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
        ]
      })

      // Only flagged columns are present in the map; others default to visible.
      expect(service.columnVisibility.value).toEqual({ alias: false })

      service.stopPolling()
    })

    it('offers toggleable columns in order, excluding select and enableHiding:false', () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [
          { id: 'select', header: '', meta: { selectColumn: true } },
          { accessorKey: 'name', header: 'Host', enableHiding: false },
          { accessorKey: 'address', header: 'IP address' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
        ]
      })

      expect(service.toggleableColumns).toEqual([
        { id: 'address', label: 'IP address' },
        { id: 'alias', label: 'Alias' }
      ])

      service.stopPolling()
    })

    it('names the filtered columns that are hidden', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        columns: [
          {
            accessorKey: 'address',
            header: 'IP address',
            meta: { filter: { type: 'string-input', field: 'address' } }
          },
          {
            accessorKey: 'alias',
            header: 'Alias',
            meta: { hidden: true, filter: { type: 'string-input', field: 'alias' } }
          }
        ]
      })

      service.filters.setColumnFilters([
        ['address', { type: 'condition', field: 'address', op: 'contains', value: '10.' }],
        ['alias', { type: 'condition', field: 'alias', op: 'contains', value: 'web' }]
      ])

      expect(service.hiddenFilteredColumnIds.value).toEqual(new Set(['alias']))

      service.stopPolling()
    })

    it('refetches when a column is revealed, whose data may never have been fetched', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [{ accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }]
      })

      await vi.advanceTimersByTimeAsync(0)
      expect(fetchBatch).toHaveBeenCalledTimes(1)

      service.updateColumnVisibility({ alias: true })
      await vi.advanceTimersByTimeAsync(0)

      expect(service.columnVisibility.value).toEqual({ alias: true })
      expect(fetchBatch).toHaveBeenCalledTimes(2)

      service.stopPolling()
    })

    it('does not refetch when a column is hidden, its data being here already', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [{ accessorKey: 'address', header: 'IP address' }]
      })

      await vi.advanceTimersByTimeAsync(0)
      expect(fetchBatch).toHaveBeenCalledTimes(1)

      service.updateColumnVisibility({ address: false })
      await vi.advanceTimersByTimeAsync(0)

      expect(service.columnVisibility.value).toEqual({ address: false })
      expect(fetchBatch).toHaveBeenCalledTimes(1)

      service.stopPolling()
    })

    it('keeps the ordering and the rows when the column carrying it is hidden', async () => {
      // Hiding a column drops neither the ordering it carries nor the listing it
      // produced: the sort survives untouched and nothing is asked of the server,
      // so the rows cannot silently come back in another order.
      const rows = [
        { id: 'b', value: 2 },
        { id: 'a', value: 1 }
      ]
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse(rows, 2, 2))
      const service = new TestService(fetchBatch, {
        columns: [{ accessorKey: 'value', header: 'Value' }]
      })

      await vi.advanceTimersByTimeAsync(0)
      service.updateSort([{ id: 'value', desc: true }])
      await vi.advanceTimersByTimeAsync(0)
      expect(fetchBatch).toHaveBeenCalledTimes(2)

      service.updateColumnVisibility({ value: false })
      await vi.advanceTimersByTimeAsync(0)

      expect(service.sortState.value).toEqual([{ id: 'value', desc: true }])
      expect(service.items.value).toEqual(rows)
      expect(fetchBatch).toHaveBeenCalledTimes(2)

      service.stopPolling()
    })

    it('refetches when a column is hidden under a search, which no longer searches it', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [{ accessorKey: 'address', header: 'IP address' }]
      })

      await vi.advanceTimersByTimeAsync(0)
      service.updateSearch('10.0.0.1')
      await vi.advanceTimersByTimeAsync(0)
      expect(fetchBatch).toHaveBeenCalledTimes(2)

      service.updateColumnVisibility({ address: false })
      await vi.advanceTimersByTimeAsync(0)

      expect(fetchBatch).toHaveBeenCalledTimes(3)

      service.stopPolling()
    })

    describe('persistence', () => {
      const STORAGE_KEY = 'test-service-columns'
      const COLUMNS: ColumnDef<TestItem>[] = [
        { id: 'select', header: '', meta: { selectColumn: true } },
        { accessorKey: 'name', header: 'Host', enableHiding: false },
        { accessorKey: 'address', header: 'IP address' },
        { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
      ]

      function makePersistingService(columnStorageKey: string = STORAGE_KEY): TestService {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          columnStorageKey
        })
        service.stopPolling()
        return service
      }

      function stored(): unknown {
        return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null')
      }

      afterEach(() => {
        localStorage.clear()
      })

      it('starts from the default set when storage is empty', () => {
        expect(makePersistingService().columnVisibility.value).toEqual({ alias: false })
      })

      it('keys a selection by view, site, user and edition', () => {
        expect(
          buildColumnStorageKey({
            view: 'all-hosts',
            site: 'heute',
            userId: 'harri',
            edition: 'community'
          })
        ).toBe('monitoring-all-hosts-columns-heute-harri-community')
      })

      it('keeps the same user on another site out of the stored selection', () => {
        // Browser storage is shared by every site served from one host, where a
        // user id can mean two unrelated accounts.
        const scope = { view: 'all-hosts', site: 'heute', userId: 'harri', edition: 'community' }
        localStorage.setItem(buildColumnStorageKey(scope), JSON.stringify({ alias: true }))

        const other = makePersistingService(buildColumnStorageKey({ ...scope, site: 'heute_2' }))
          .columnVisibility.value

        expect(other).toEqual({ alias: false })
      })

      it('restores a stored selection over the defaults', () => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ alias: true, address: false }))

        expect(makePersistingService().columnVisibility.value).toEqual({
          alias: true,
          address: false
        })
      })

      it('writes a changed selection to storage', async () => {
        const service = makePersistingService()

        service.updateColumnVisibility({ alias: true })
        await nextTick()

        expect(stored()).toEqual({ alias: true })
      })

      it('writes the default set back when the selection is reset', async () => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ alias: true }))
        const service = makePersistingService()

        service.resetColumnVisibility()
        await nextTick()

        expect(stored()).toEqual({ alias: false })
      })

      it('ignores stored entries for columns that are no longer offered', () => {
        // 'gone' was dropped from the table and 'name' has become fixed since
        // this selection was stored; neither may still hide anything.
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ gone: false, name: false, alias: true }))

        expect(makePersistingService().columnVisibility.value).toEqual({ alias: true })
      })

      it('falls back to the defaults when storage holds something unusable', () => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(['alias']))

        expect(makePersistingService().columnVisibility.value).toEqual({ alias: false })
      })

      it('leaves the stored selection alone when a click narrows the listing', async () => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ alias: true, address: false }))
        const service = makePersistingService()

        service.showOnly({ type: 'condition', field: 'groups', op: 'one_of', value: ['linux'] })
        await nextTick()

        expect(service.columnVisibility.value).toEqual({ alias: false, groups: true })
        expect(stored()).toEqual({ alias: true, address: false })
      })

      it('keeps the selection in memory when no storage key is given', async () => {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS
        })
        service.stopPolling()

        service.updateColumnVisibility({ alias: true })
        await nextTick()

        expect(localStorage.length).toBe(0)
      })
    })

    it('resetColumnVisibility restores the default column set', () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [
          { accessorKey: 'address', header: 'IP address' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
        ]
      })

      service.updateColumnVisibility({ alias: true, address: false })
      expect(service.columnVisibility.value).toEqual({ alias: true, address: false })

      service.resetColumnVisibility()
      expect(service.columnVisibility.value).toEqual({ alias: false })

      service.stopPolling()
    })
  })

  describe('showOnly', () => {
    const GROUP_LINUX: ColumnCondition = {
      type: 'condition',
      field: 'groups',
      op: 'one_of',
      value: ['linux']
    }

    it('narrows the listing to the condition alone, dropping the filter and search before', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch)
      service.filters.setQueryNode({
        type: 'condition',
        field: 'acknowledged',
        op: 'eq',
        value: true
      })
      service.updateSearch('web')
      await vi.advanceTimersByTimeAsync(0)

      service.showOnly(GROUP_LINUX)
      await vi.advanceTimersByTimeAsync(0)

      expect(service.filterState.value).toStrictEqual(GROUP_LINUX)
      expect(service.appliedSearchQuery.value).toBe('')

      service.stopPolling()
    })

    it('shows the default columns plus the one filtered on', () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [
          { accessorKey: 'address', header: 'IP address' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } },
          { accessorKey: 'groups', header: 'Groups', meta: { hidden: true } }
        ]
      })
      service.updateColumnVisibility({ address: false, alias: true, groups: false })

      service.showOnly(GROUP_LINUX)

      expect(service.columnVisibility.value).toEqual({ alias: false, groups: true })

      service.stopPolling()
    })
  })

  describe('paging', () => {
    function makePagedService(matched: number, pageSize: number, maxOffset?: number) {
      const items = Array.from({ length: pageSize }, (_unused, index) => ({
        id: `item-${index}`,
        value: index
      }))
      // Echo back whichever offset was asked for, the way a paging backend does.
      // The holder breaks the cycle: the mock is needed to build the service.
      const paged: { service?: TestService } = {}
      const fetchBatch = vi.fn().mockImplementation(() =>
        Promise.resolve({
          items,
          meta: {
            limit: pageSize,
            matched,
            total: matched,
            offset: paged.service?.offset.value ?? 0,
            ...(maxOffset === undefined ? {} : { maxOffset })
          }
        })
      )
      const service = new TestService(fetchBatch, { limitTiers: [pageSize] })
      paged.service = service
      return { fetchBatch, service }
    }

    it('starts unpaged, with no offset and no ceiling', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch)

      await vi.advanceTimersByTimeAsync(0)

      expect(service.offset.value).toBe(0)
      // A listing whose backend does not page never reports one.
      expect(service.maxOffset.value).toBeNull()
      expect(service.hasPreviousPage.value).toBe(false)

      service.stopPolling()
    })

    it('reports the page bounds of the visible rows', async () => {
      const { service } = makePagedService(1000, 100)
      await vi.advanceTimersByTimeAsync(0)

      expect(service.pageFirst.value).toBe(1)
      expect(service.pageLast.value).toBe(100)

      service.stopPolling()
    })

    it('reports zero bounds while nothing matched', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch)
      await vi.advanceTimersByTimeAsync(0)

      expect(service.pageFirst.value).toBe(0)
      expect(service.pageLast.value).toBe(0)

      service.stopPolling()
    })

    it('nextPage steps by the page size and refetches', async () => {
      const { fetchBatch, service } = makePagedService(1000, 100)
      await vi.advanceTimersByTimeAsync(0)

      service.nextPage()
      await vi.advanceTimersByTimeAsync(0)

      expect(service.offset.value).toBe(100)
      expect(fetchBatch).toHaveBeenCalledTimes(2)

      service.stopPolling()
    })

    it('previousPage steps back and never below zero', async () => {
      const { service } = makePagedService(1000, 100)
      await vi.advanceTimersByTimeAsync(0)

      service.setOffset(50)
      await vi.advanceTimersByTimeAsync(0)
      service.previousPage()
      await vi.advanceTimersByTimeAsync(0)

      expect(service.offset.value).toBe(0)

      service.stopPolling()
    })

    it('has no next page once the matched rows run out', async () => {
      const { service } = makePagedService(100, 100)
      await vi.advanceTimersByTimeAsync(0)

      expect(service.hasNextPage.value).toBe(false)

      service.stopPolling()
    })

    it('stops at the offset ceiling the backend reports', async () => {
      const { service } = makePagedService(1_000_000, 100, 150)
      await vi.advanceTimersByTimeAsync(0)

      // 100 is still within the ceiling, 200 would exceed it.
      expect(service.hasNextPage.value).toBe(true)
      service.setOffset(100)
      await vi.advanceTimersByTimeAsync(0)
      expect(service.hasNextPage.value).toBe(false)

      service.stopPolling()
    })

    it.each([
      ['updateSearch', (service: TestService) => service.updateSearch('web')],
      ['updateSort', (service: TestService) => service.updateSort([{ id: 'name', desc: false }])],
      [
        'updateFilters',
        (service: TestService) =>
          service.updateFilters({ type: 'condition', field: 'name', op: 'contains', value: 'web' })
      ],
      ['setRequestedLimit', (service: TestService) => service.setRequestedLimit(1000)]
    ])('%s resets the offset, because it invalidates the page', async (_name, narrow) => {
      const { service } = makePagedService(1000, 100)
      await vi.advanceTimersByTimeAsync(0)
      service.setOffset(300)
      await vi.advanceTimersByTimeAsync(0)
      expect(service.offset.value).toBe(300)

      narrow(service)

      expect(service.offset.value).toBe(0)

      service.stopPolling()
    })

    it('trusts the offset the backend served over the requested one', async () => {
      const fetchBatch = vi.fn().mockResolvedValue({
        items: [{ id: 'a', value: 1 }],
        meta: { limit: 100, matched: 500, total: 500, offset: 42 }
      })
      const service = new TestService(fetchBatch, { limitTiers: [100] })

      await vi.advanceTimersByTimeAsync(0)

      expect(service.offset.value).toBe(42)

      service.stopPolling()
    })
  })

  describe('initialState', () => {
    it('feeds columns, sort and limit into the first fetch, called exactly once', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        columns: [
          { accessorKey: 'address', header: 'IP address' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
        ],
        limitTiers: [100, 1000],
        initialState: { cols: ['alias'], sort: [{ id: 'name', desc: true }], limit: 1000 }
      })

      expect(service.columnVisibility.value).toEqual({ address: false, alias: true })
      expect(service.sortState.value).toEqual([{ id: 'name', desc: true }])
      expect(service.requestedLimit.value).toBe(1000)

      await vi.advanceTimersByTimeAsync(0)

      expect(fetchBatch).toHaveBeenCalledTimes(1)

      service.stopPolling()
    })

    it('pauses the refresh when the initial limit is unlimited', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        limitTiers: [1000],
        mayRemoveLimit: true,
        initialState: { limit: null }
      })

      expect(service.requestedLimit.value).toBeNull()
      expect(service.manualPaused.value).toBe(true)

      service.stopPolling()
    })

    it('leaves columns, sort and limit at their defaults when no initial state is given', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        columns: [{ accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }],
        limitTiers: [1000]
      })

      expect(service.columnVisibility.value).toEqual({ alias: false })
      expect(service.sortState.value).toEqual([])
      expect(service.requestedLimit.value).toBe(1000)

      service.stopPolling()
    })

    describe('column seeding and local storage', () => {
      const STORAGE_KEY = 'test-service-initial-state-columns'
      const COLUMNS: ColumnDef<TestItem>[] = [
        { accessorKey: 'name', header: 'Host', enableHiding: false },
        { accessorKey: 'address', header: 'IP address' },
        { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
      ]

      afterEach(() => {
        localStorage.clear()
      })

      it('an initial column list wins over what is already stored', () => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ alias: true }))

        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          columnStorageKey: STORAGE_KEY,
          initialState: { cols: ['address'] }
        })

        expect(service.columnVisibility.value).toEqual({ address: true, alias: false })

        service.stopPolling()
      })

      it('does not write the seeded selection to storage', async () => {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          columnStorageKey: STORAGE_KEY,
          initialState: { cols: ['address'] }
        })
        await nextTick()

        expect(localStorage.getItem(STORAGE_KEY)).toBeNull()

        service.stopPolling()
      })

      it("still persists the user's own next change", async () => {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          columnStorageKey: STORAGE_KEY,
          initialState: { cols: ['address'] }
        })

        service.updateColumnVisibility({ alias: true })
        await nextTick()

        expect(JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null')).toEqual({ alias: true })

        service.stopPolling()
      })
    })
  })

  describe('tableStateSchema', () => {
    it('sources hideable ids, default visibility and offered limits from the schema, not from columns/limitTiers/mayRemoveLimit', () => {
      const columns: ColumnDef<TestItem>[] = [
        { accessorKey: 'id', header: 'Id', enableHiding: false },
        { accessorKey: 'value', header: 'Value' }
      ]
      const tableStateSchema: TableStateSchema = {
        hideable: ['value'],
        sortable: new Set(['value']),
        defaultSort: [],
        defaultVisibility: { value: false },
        offeredLimits: [42, 99]
      }
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        columns,
        limitTiers: [1000, 5000],
        mayRemoveLimit: true,
        tableStateSchema
      })

      // computeDefaultVisibility(columns) alone would give {} - the schema's { value: false } wins.
      expect(service.columnVisibility.value).toEqual({ value: false })
      expect(service.toggleableColumns).toEqual([{ id: 'value', label: 'Value' }])
      // buildOfferedLimits(limitTiers, mayRemoveLimit) alone would give [1000, 5000, null].
      expect(service.offeredLimits).toEqual([42, 99])
      expect(service.requestedLimit.value).toBe(42)

      service.stopPolling()
    })

    it('falls back to the raw id as a label when the schema names a column absent from columns', () => {
      const tableStateSchema: TableStateSchema = {
        hideable: ['phantom'],
        sortable: new Set(),
        defaultSort: [],
        defaultVisibility: {},
        offeredLimits: [1000]
      }
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        columns: [],
        tableStateSchema
      })

      expect(service.toggleableColumns).toEqual([{ id: 'phantom', label: 'phantom' }])

      service.stopPolling()
    })
  })

  describe('default sort', () => {
    const tableStateSchema: TableStateSchema = {
      hideable: [],
      sortable: new Set(['name', 'value']),
      defaultSort: [{ id: 'name', desc: false }],
      defaultVisibility: {},
      offeredLimits: [1000]
    }

    it('starts with the default sort when no initial sort is given', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        tableStateSchema
      })

      expect(service.sortState.value).toEqual([{ id: 'name', desc: false }])

      service.stopPolling()
    })

    it('returns to the default sort and fetches with it once the user clears theirs', async () => {
      const fetchedWith: SortingState[] = []
      const service: TestService = new TestService(
        vi.fn().mockImplementation(() => {
          fetchedWith.push(service.sortState.value)
          return Promise.resolve(makeResponse([], 0, 0))
        }),
        { tableStateSchema, initialState: { sort: [{ id: 'value', desc: true }] } }
      )
      await vi.advanceTimersByTimeAsync(0)

      service.updateSort([])
      await vi.advanceTimersByTimeAsync(0)

      expect(fetchedWith).toEqual([[{ id: 'value', desc: true }], [{ id: 'name', desc: false }]])

      service.stopPolling()
    })

    it('extends the default sort by a column added to it', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        tableStateSchema
      })

      service.updateSort([
        { id: 'name', desc: false },
        { id: 'value', desc: true }
      ])

      expect(service.sortState.value).toEqual([
        { id: 'name', desc: false },
        { id: 'value', desc: true }
      ])

      service.stopPolling()
    })

    it('keeps the default sort when it is picked again', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        tableStateSchema
      })

      service.updateSort([{ id: 'name', desc: false }])

      expect(service.sortState.value).toEqual([{ id: 'name', desc: false }])

      service.stopPolling()
    })

    it('leaves the listing unsorted once cleared when there is no default sort', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        tableStateSchema: { ...tableStateSchema, defaultSort: [] },
        initialState: { sort: [{ id: 'value', desc: true }] }
      })

      service.updateSort([])

      expect(service.sortState.value).toEqual([])

      service.stopPolling()
    })
  })

  describe('tableState', () => {
    it('mirrors the current columns, sort and limit', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        columns: [
          { accessorKey: 'address', header: 'IP address' },
          { accessorKey: 'alias', header: 'Alias', meta: { hidden: true } }
        ],
        limitTiers: [1000, 5000]
      })

      expect(service.tableState.value).toEqual({ cols: ['address'], sort: [], limit: 1000 })

      service.updateColumnVisibility({ alias: true })
      service.updateSort([{ id: 'name', desc: false }])
      service.setRequestedLimit(5000)

      expect(service.tableState.value).toEqual({
        cols: ['address', 'alias'],
        sort: [{ id: 'name', desc: false }],
        limit: 5000
      })

      service.stopPolling()
    })
  })

  describe('appliedSearchQuery', () => {
    it('a live keystroke does not leak into a background poll fetch', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch)

      await vi.advanceTimersByTimeAsync(0)
      service.updateSearch('web')
      await vi.advanceTimersByTimeAsync(0)
      expect(service.appliedSearchQuery.value).toBe('web')

      // Mirrors the live v-model binding: typing without submitting.
      service.searchQuery.value = 'web01'

      service.refresh()
      await vi.advanceTimersByTimeAsync(0)

      expect(service.appliedSearchQuery.value).toBe('web')
      expect(service.committedSearchQuery.value).toBe('web')

      service.stopPolling()
    })
  })

  describe('initialFilterState', () => {
    it('seeds the filter and search into the first fetch, called exactly once', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const filter: FilterNode = { type: 'condition', field: 'name', op: 'contains', value: 'web' }
      const service = new TestService(fetchBatch, {
        initialFilterState: { filter, search: 'web01' }
      })

      expect(service.filterState.value).toEqual(filter)
      expect(service.searchQuery.value).toBe('web01')
      expect(service.appliedSearchQuery.value).toBe('web01')

      await vi.advanceTimersByTimeAsync(0)
      expect(fetchBatch).toHaveBeenCalledTimes(1)

      service.stopPolling()
    })

    it('also seeds the column-filter store, not just the mirrored filterState', () => {
      const filter: FilterNode = { type: 'condition', field: 'name', op: 'contains', value: 'web' }
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        initialFilterState: { filter }
      })

      expect(service.filters.filterNode.value).toEqual(filter)

      service.stopPolling()
    })

    describe('with the filtered columns to show', () => {
      const STORAGE_KEY = 'test-service-filtered-columns'
      const ALIAS_FILTER: FilterNode = {
        type: 'condition',
        field: 'alias',
        op: 'contains',
        value: 'web'
      }
      const COLUMNS: ColumnDef<TestItem>[] = [
        {
          accessorKey: 'alias',
          header: 'Alias',
          meta: { hidden: true, filter: { type: 'string-input', field: 'alias' } }
        },
        { accessorKey: 'value', header: 'Value', meta: { hidden: true } }
      ]

      afterEach(() => {
        localStorage.clear()
      })

      it('shows a hidden column the filter narrows', () => {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          initialFilterState: { filter: ALIAS_FILTER },
          showFilteredColumns: true
        })

        expect(service.columnVisibility.value).toEqual({ alias: true, value: false })

        service.stopPolling()
      })

      it('does not write the shown columns to storage', async () => {
        const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
          columns: COLUMNS,
          columnStorageKey: STORAGE_KEY,
          initialFilterState: { filter: ALIAS_FILTER },
          showFilteredColumns: true
        })
        await nextTick()

        expect(localStorage.getItem(STORAGE_KEY)).toBeNull()

        service.stopPolling()
      })
    })

    it('shows a quick filter as active when the seed matches its conditions', () => {
      const filter: FilterNode = {
        type: 'and',
        children: [
          { type: 'condition', field: 'acknowledged', op: 'eq', value: false },
          { type: 'condition', field: 'in_downtime', op: 'eq', value: false }
        ]
      }
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)), {
        quickFilters: [{ label: 'Unhandled', filter }],
        initialFilterState: { filter: structuredClone(filter) }
      })

      expect(service.filters.quickFilters[0]!.isActive.value).toBe(true)

      service.stopPolling()
    })

    it('clearAllFilters empties a seeded filter and search rather than returning to them', async () => {
      const fetchBatch = vi.fn().mockResolvedValue(makeResponse([], 0, 0))
      const service = new TestService(fetchBatch, {
        initialFilterState: {
          filter: { type: 'condition', field: 'name', op: 'contains', value: 'web' },
          search: 'web01'
        }
      })
      await vi.advanceTimersByTimeAsync(0)

      service.clearAllFilters()
      await vi.advanceTimersByTimeAsync(0)

      expect(service.filterUrlState.value).toEqual({ filter: undefined, search: '' })

      service.stopPolling()
    })

    it('leaves filter and search at their defaults when no initial filter state is given', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)))

      expect(service.filterState.value).toBeUndefined()
      expect(service.searchQuery.value).toBe('')

      service.stopPolling()
    })
  })

  describe('filterUrlState', () => {
    it('mirrors the current filter and applied search', () => {
      const service = new TestService(vi.fn().mockResolvedValue(makeResponse([], 0, 0)))

      expect(service.filterUrlState.value).toEqual({ filter: undefined, search: '' })

      service.updateSearch('web01')
      const filter: FilterNode = { type: 'condition', field: 'name', op: 'contains', value: 'web' }
      service.updateFilters(filter)

      expect(service.filterUrlState.value).toEqual({ filter, search: 'web01' })

      service.stopPolling()
    })

    it('reflects the applied search immediately, not gated on the fetch resolving', async () => {
      let resolveFetch: (value: PagedResponse<TestItem>) => void = () => {}
      const fetchBatch = vi
        .fn()
        .mockResolvedValueOnce(makeResponse([], 0, 0))
        .mockImplementationOnce(
          () =>
            new Promise<PagedResponse<TestItem>>((resolve) => {
              resolveFetch = resolve
            })
        )
      const service = new TestService(fetchBatch)

      await vi.advanceTimersByTimeAsync(0)
      service.updateSearch('web01')

      expect(service.filterUrlState.value.search).toBe('web01')

      resolveFetch(makeResponse([], 0, 0))
      await vi.advanceTimersByTimeAsync(0)
      service.stopPolling()
    })
  })
})

describe('display options storage', () => {
  it('keys a choice by view, site, user and edition', () => {
    expect(
      buildDisplayOptionsStorageKey({
        view: 'all-hosts',
        site: 'heute',
        userId: 'harri',
        edition: 'community'
      })
    ).toBe('monitoring-all-hosts-display-options-heute-harri-community')
  })

  it('restores a stored choice', () => {
    expect(
      sanitizeDisplayOptions({
        dateFormat: '%d.%m.%Y',
        timestampFormat: 'abs',
        textWrapping: 'wrap'
      })
    ).toEqual({ dateFormat: '%d.%m.%Y', timestampFormat: 'abs', textWrapping: 'wrap' })
  })

  it('falls back to the default date format when storage holds one that is no longer offered', () => {
    expect(
      sanitizeDisplayOptions({
        dateFormat: 'yyyy/mm/dd',
        timestampFormat: 'abs',
        textWrapping: 'wrap'
      })
    ).toEqual({ dateFormat: '%Y-%m-%d', timestampFormat: 'abs', textWrapping: 'wrap' })
  })

  it('clips text when storage predates the text wrapping choice', () => {
    expect(sanitizeDisplayOptions({ dateFormat: '%d.%m.%Y', timestampFormat: 'abs' })).toEqual({
      dateFormat: '%d.%m.%Y',
      timestampFormat: 'abs',
      textWrapping: 'clip'
    })
  })

  it('falls back to the defaults when storage holds something unusable', () => {
    expect(sanitizeDisplayOptions(['abs'])).toEqual({
      dateFormat: '%Y-%m-%d',
      timestampFormat: 'mixed',
      textWrapping: 'clip'
    })
  })
})
