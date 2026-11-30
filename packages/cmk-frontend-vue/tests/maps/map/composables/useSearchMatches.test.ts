/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import { useSearchMatches } from '@/maps/map/composables/useSearchMatches'
import type { SearchMatch } from '@/maps/types/api'
import { parseFilterTerms } from '@/maps/utils/objectFilter'

import { fakeMapsServices, runWithServices } from '../../support/services'

let services: ReturnType<typeof fakeMapsServices>

beforeEach(() => {
  vi.useFakeTimers()
  services = fakeMapsServices()
})

afterEach(() => {
  vi.useRealTimers()
})

function searching(needle: string) {
  const query = ref(needle)
  const hosts = ref(['app01', 'db01'])
  const found = runWithServices(services, () =>
    useSearchMatches({
      terms: () => parseFilterTerms(query.value),
      hostNames: () => hosts.value
    })
  )
  return { query, hosts, found }
}

function answer(matches: SearchMatch[]): void {
  vi.mocked(services.apis.objects.searchMembers).mockResolvedValue(matches)
}

describe('useSearchMatches', () => {
  it('asks once typing pauses, among the hosts the map shows', async () => {
    answer([{ hosts: ['app01'], services: [] }])
    const { found } = searching('h:a hl:os:linux')
    await vi.advanceTimersByTimeAsync(249)
    expect(services.apis.objects.searchMembers).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)

    expect(services.apis.objects.searchMembers).toHaveBeenCalledWith(
      [{ kind: 'hostlabel', value: 'os:linux' }],
      ['app01', 'db01']
    )
    const [, term] = parseFilterTerms('h:a hl:os:linux')
    expect(found.matches(term!, 'app01', null)).toBe(true)
    expect(found.matches(term!, 'db01', null)).toBe(false)
  })

  it('matches a service label by host and service', async () => {
    answer([{ hosts: [], services: [{ host: 'app01', service: 'CPU load' }] }])
    const { found } = searching('sl:tier:gold')
    await vi.runAllTimersAsync()

    const [term] = parseFilterTerms('sl:tier:gold')
    expect(found.matches(term!, 'app01', 'CPU load')).toBe(true)
    expect(found.matches(term!, 'app01', null)).toBe(false)
  })

  it('asks nothing for a search the map answers itself', async () => {
    const { query, hosts } = searching('h:app id:web')
    hosts.value = ['web01']
    query.value = 'app'
    await vi.runAllTimersAsync()

    expect(services.apis.objects.searchMembers).not.toHaveBeenCalled()
  })

  it('asks for the groups of the hosts, which a map does not hold', async () => {
    searching('hg:Web')
    await vi.runAllTimersAsync()

    expect(services.apis.objects.searchMembers).toHaveBeenCalledWith(
      [{ kind: 'hostgroup', value: 'web' }],
      ['app01', 'db01']
    )
  })

  it('drops an answer the search has moved on from', async () => {
    let first!: (matches: SearchMatch[]) => void
    vi.mocked(services.apis.objects.searchMembers)
      .mockImplementationOnce(() => new Promise((resolve) => (first = resolve)))
      .mockResolvedValueOnce([{ hosts: ['db01'], services: [] }])
    const { query, found } = searching('tg:prod')
    await vi.runAllTimersAsync()
    query.value = 'tg:test'
    await nextTick()
    await vi.runAllTimersAsync()
    first([{ hosts: ['app01'], services: [] }])
    await vi.runAllTimersAsync()

    const [prod] = parseFilterTerms('tg:prod')
    const [test] = parseFilterTerms('tg:test')
    expect(found.matches(prod!, 'app01', null)).toBe(false)
    expect(found.matches(test!, 'db01', null)).toBe(true)
  })

  it('says a failed search instead of matching nothing silently', async () => {
    vi.mocked(services.apis.objects.searchMembers).mockRejectedValue(new Error('Livestatus down'))
    searching('tg:prod')
    // Not all timers: the toast would time out too.
    await vi.advanceTimersByTimeAsync(250)

    expect(services.toasts.toasts.value.map((toast) => toast.message)).toEqual(['Livestatus down'])
  })

  it('keeps the answer while the same hosts come in another order', async () => {
    answer([{ hosts: ['app01'], services: [] }])
    const { hosts, found } = searching('tg:prod')
    await vi.runAllTimersAsync()
    hosts.value = ['db01', 'app01']
    await nextTick()
    await vi.runAllTimersAsync()

    expect(services.apis.objects.searchMembers).toHaveBeenCalledTimes(1)
    const [term] = parseFilterTerms('tg:prod')
    expect(found.matches(term!, 'app01', null)).toBe(true)
  })

  it('asks a long search in parts, each within what one request takes', async () => {
    vi.mocked(services.apis.objects.searchMembers).mockImplementation(async (terms) =>
      terms.map((term) => ({ hosts: term.value === 'f' ? ['db01'] : [], services: [] }))
    )
    const { found } = searching('tg:a tg:b tg:c tg:d tg:e tg:f tg:a')
    await vi.runAllTimersAsync()

    expect(
      vi.mocked(services.apis.objects.searchMembers).mock.calls.map(([terms]) => terms.length)
    ).toEqual([5, 1])
    const [, , , , , last] = parseFilterTerms('tg:a tg:b tg:c tg:d tg:e tg:f')
    expect(found.matches(last!, 'db01', null)).toBe(true)
  })
})
