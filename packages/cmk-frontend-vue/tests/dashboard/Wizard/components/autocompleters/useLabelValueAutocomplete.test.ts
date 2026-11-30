/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Autocompleter } from 'cmk-shared-typing/typescript/vue_formspec_components'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, nextTick, ref } from 'vue'

import { useLabelValueAutocomplete } from '@/dashboard/components/Wizard/components/autocompleters/useLabelValueAutocomplete'
import type { LabelValueItem } from '@/dashboard/components/Wizard/types'

import { useAnsweredRequestsAfterEach, useRequestRecords } from '@tests/dashboard/apiHandlers'
import { restAutocompleter } from '@tests/lib/autocompleters'

import { flushPromises } from '../../../utils.ts'

type Choices = Array<[string, string]>

const lookups = useRequestRecords<(choices: Choices) => void>()
const server = useMswServer(
  restAutocompleter(() => new Promise<Choices>((resolve) => lookups.push(resolve)))
)
const unansweredRequests = useAnsweredRequestsAfterEach(server)

afterEach(() =>
  vi.waitFor(() => {
    lookups.forEach((resolve) => resolve([]))
    expect(unansweredRequests.size).toBe(0)
  })
)

async function answer(index: number, choices: Choices): Promise<void> {
  await vi.waitFor(() => expect(lookups.length).toBeGreaterThan(index))
  const unanswered = unansweredRequests.size
  lookups[index]!(choices)
  await vi.waitFor(() => expect(unansweredRequests.size).toBe(unanswered - 1))
  await flushPromises()
}

const autocompleter = computed<Autocompleter>(() => ({
  fetch_method: 'rest_autocomplete',
  data: { ident: 'monitored_metrics', params: {} }
}))

const setUp = () => {
  const model = ref<LabelValueItem | null>(null)
  return { model, ...useLabelValueAutocomplete(model, autocompleter) }
}

describe('useLabelValueAutocomplete', () => {
  it('commits the selected value before the suggestions are fetched', async () => {
    const { model, internalValue } = setUp()

    internalValue.value = 'util'
    await vi.waitFor(() => expect(lookups).toHaveLength(1))

    expect(model.value).toEqual({ value: 'util', label: 'util' })
  })

  it('refines the label once the suggestions resolve', async () => {
    const { model, internalValue } = setUp()

    internalValue.value = 'util'
    await nextTick()
    await answer(0, [['util', 'CPU utilization']])

    expect(model.value).toEqual({ value: 'util', label: 'CPU utilization' })
  })

  it('ignores a response that a newer selection has superseded', async () => {
    const { model, internalValue } = setUp()

    internalValue.value = 'util'
    await nextTick()
    internalValue.value = 'mem_used'
    await nextTick()

    await answer(1, [['mem_used', 'Memory used']])
    await answer(0, [['util', 'CPU utilization']])

    expect(model.value).toEqual({ value: 'mem_used', label: 'Memory used' })
  })

  it('keeps the model cleared when the value is reset while a fetch is in flight', async () => {
    const { model, internalValue } = setUp()

    internalValue.value = 'util'
    await nextTick()
    internalValue.value = null
    await nextTick()
    await answer(0, [['util', 'CPU utilization']])

    expect(model.value).toBeNull()
  })

  it('ignores a response for a value that was left and selected again', async () => {
    const { model, internalValue } = setUp()

    internalValue.value = 'util'
    await nextTick()
    internalValue.value = null
    await nextTick()
    internalValue.value = 'util'
    await nextTick()

    await answer(1, [['util', 'CPU utilization']])
    await answer(0, [['util', 'Superseded lookup']])

    expect(model.value).toEqual({ value: 'util', label: 'CPU utilization' })
  })

  it('stays pending when a lookup for an earlier selection of the same value returns', async () => {
    const { internalValue, pending } = setUp()

    internalValue.value = 'util'
    await nextTick()
    internalValue.value = null
    await nextTick()
    internalValue.value = 'util'
    await nextTick()

    await answer(0, [['util', 'Superseded lookup']])

    expect(pending.value).toBe(true)
  })

  it('reports pending until the fetch that owns the current value resolves', async () => {
    const { internalValue, pending } = setUp()

    expect(pending.value).toBe(false)

    internalValue.value = 'util'
    await nextTick()
    internalValue.value = 'mem_used'
    await nextTick()
    expect(pending.value).toBe(true)

    await answer(0, [['util', 'CPU utilization']])
    expect(pending.value).toBe(true)

    await answer(1, [['mem_used', 'Memory used']])
    expect(pending.value).toBe(false)
  })
})
