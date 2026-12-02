/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { HostServicesService } from '@/monitoring/host-services/services/HostServicesService'
import type {
  HostEntry,
  HostRef,
  HostServiceEntry,
  HostServicesResponse
} from '@/monitoring/shared/api/types'
import { DEFAULT_BATCH_SIZE } from '@/monitoring/shared/constants'
import { RowsNotLoadedError } from '@/monitoring/shared/services/MonitoringService'

import { makeKeyShortcutService } from '../../shared/services/testHelpers'

const HOST: HostRef = { name: 'web-1', site_id: 'local' }

function makeServicesResponse(
  services: HostServiceEntry[],
  matched: number,
  total: number
): HostServicesResponse {
  return {
    services,
    meta: {
      hostname: HOST.name,
      site_id: HOST.site_id,
      limit: DEFAULT_BATCH_SIZE,
      matched,
      total,
      unreachable_sites: [],
      unsupported_sites: []
    }
  }
}

function makeHost(overrides: Partial<HostEntry> = {}): HostEntry {
  return {
    name: HOST.name,
    state: 'UP',
    is_flapping: false,
    stale: false,
    site_id: HOST.site_id,
    legacy_host_status_link: 'view.py?view_name=hoststatus',
    ...overrides
  }
}

function makeService(overrides: Partial<HostServiceEntry> = {}): HostServiceEntry {
  return {
    name: 'CPU load',
    state: 'OK',
    is_flapping: false,
    stale: false,
    summary: 'OK - 15 min load: 0.5',
    last_check: 1783942710,
    last_state_change: 1783942740,
    ...overrides
  }
}

function makeFetchHost() {
  return vi.fn(
    async (_host: HostRef, _signal?: AbortSignal): Promise<HostEntry | null> => makeHost()
  )
}

describe('HostServicesService', () => {
  let service: HostServicesService | null = null
  let fetchHost: ReturnType<typeof makeFetchHost>

  beforeEach(() => {
    vi.useFakeTimers()
    fetchHost = makeFetchHost()
  })

  afterEach(() => {
    service?.stopPolling()
    service = null
    vi.useRealTimers()
  })

  it('calls api.fetchServices on construction and populates items/counts', async () => {
    const entry = makeService()
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([entry], 1, 10))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)

    expect(fetchServices).toHaveBeenCalledTimes(1)
    expect(service.items.value).toEqual([entry])
    expect(service.matched.value).toBe(1)
    expect(service.total.value).toBe(10)
    expect(service.fetchState.value).toBe('idle')
  })

  it('requests the services of the host it was built for', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)

    expect(fetchServices).toHaveBeenLastCalledWith(
      HOST,
      {
        limit: DEFAULT_BATCH_SIZE,
        sort: [],
        searchQuery: '',
        filter: undefined,
        fields: [
          'labels',
          'tags',
          'contacts',
          'contact_groups',
          'groups',
          'graphs_link',
          'custom_icons'
        ]
      },
      expect.any(AbortSignal)
    )
  })

  it('passes sort state to api.fetchServices after updateSort is called', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)

    service.updateSort([{ id: 'state', desc: true }])
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchServices).toHaveBeenLastCalledWith(
      { ...HOST },
      {
        limit: DEFAULT_BATCH_SIZE,
        sort: [{ id: 'state', desc: true }],
        searchQuery: '',
        filter: undefined,
        fields: [
          'labels',
          'tags',
          'contacts',
          'contact_groups',
          'groups',
          'graphs_link',
          'custom_icons'
        ]
      },
      expect.any(AbortSignal)
    )
  })

  it('passes the search query to api.fetchServices after updateSearch is called', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)

    service.updateSearch('CPU')
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchServices).toHaveBeenLastCalledWith(
      { ...HOST },
      {
        limit: DEFAULT_BATCH_SIZE,
        sort: [],
        searchQuery: 'CPU',
        filter: undefined,
        fields: [
          'labels',
          'tags',
          'contacts',
          'contact_groups',
          'groups',
          'graphs_link',
          'custom_icons'
        ]
      },
      expect.any(AbortSignal)
    )
  })

  it('reads the host alongside the services', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)

    expect(fetchHost).toHaveBeenCalledWith(HOST, expect.any(AbortSignal), undefined)
    expect(service.hostEntry.value).toEqual(makeHost())
  })

  it('asks for the host fields the page needs', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService(),
      { hostFields: ['setup_access'] }
    )

    await vi.advanceTimersByTimeAsync(0)

    expect(fetchHost).toHaveBeenCalledWith(HOST, expect.any(AbortSignal), ['setup_access'])
  })

  it('re-reads the host on every refresh, so its state follows the table', async () => {
    const fetchServices = vi.fn().mockResolvedValue(makeServicesResponse([], 0, 0))
    fetchHost.mockResolvedValueOnce(makeHost({ state: 'UP' }))
    fetchHost.mockResolvedValueOnce(makeHost({ state: 'DOWN' }))
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )

    await vi.advanceTimersByTimeAsync(0)
    expect(service.hostEntry.value?.state).toBe('UP')

    service.refresh()
    await vi.advanceTimersByTimeAsync(0)

    expect(service.hostEntry.value?.state).toBe('DOWN')
  })

  it('exports the shown columns of the loaded services', async () => {
    const fetchServices = vi
      .fn()
      .mockResolvedValue(
        makeServicesResponse([makeService(), makeService({ name: 'Memory', state: 'WARN' })], 2, 2)
      )
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService(),
      {
        columns: [
          { accessorKey: 'name', header: 'Service' },
          { accessorKey: 'state', header: 'State' },
          { accessorKey: 'summary', header: 'Summary' }
        ]
      }
    )
    await vi.advanceTimersByTimeAsync(0)

    service.updateColumnVisibility({ summary: false })

    expect(await (await service.export()).file('csv').text()).toBe(
      '"name";"state"\n"CPU load";"OK"\n"Memory";"WARN"\n'
    )
  })

  it('exports nothing when the services could not be loaded', async () => {
    const fetchServices = vi.fn().mockRejectedValue(new Error('boom'))
    vi.spyOn(console, 'error').mockImplementation(() => {})
    service = new HostServicesService(
      { fetchServices },
      { fetchHost },
      HOST,
      makeKeyShortcutService()
    )
    await vi.advanceTimersByTimeAsync(0)

    await expect(service.export()).rejects.toThrow(RowsNotLoadedError)
  })
})
