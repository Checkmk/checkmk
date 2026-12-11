/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { userEvent } from '@testing-library/user-event'
import { cleanup, render, screen, waitFor } from '@testing-library/vue'
import {
  type WizardContext,
  wizardContextProvider
} from 'cmk-ui-library/components/CmkWizard/utils.ts'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { afterEach, expect, test, vi } from 'vitest'
import { defineComponent, ref } from 'vue'

import NameStep from '@/mode-alerts/steps/NameStep.vue'
import { type AlertModel, emptyAlert } from '@/mode-alerts/types'

import { MAIN_FOLDER } from './conditions-spec'

const API_BASE = `${location.protocol}//${location.host}/api/internal`
const LIST_URL = `${API_BASE}/domain-types/telemetry_alert/collections/all`

const server = useMswServer()

afterEach(() => {
  cleanup()
})

function serveExisting(ids: string[]) {
  server.use(
    untypedHttp.get(LIST_URL, () =>
      HttpResponse.json({ value: ids.map((id) => ({ id, domainType: 'telemetry_alert' })) })
    )
  )
}

function serveListError() {
  server.use(untypedHttp.get(LIST_URL, () => HttpResponse.json({ title: 'Boom' }, { status: 500 })))
}

function renderStep() {
  const model = ref<AlertModel>(emptyAlert({ folder_path: MAIN_FOLDER }))
  const navigation = {
    next: vi.fn<() => void>(),
    prev: vi.fn<() => void>(),
    goto: vi.fn<(index: number) => void>()
  }
  const context: WizardContext = {
    mode: () => 'guided',
    isSelected: () => true,
    navigation
  }
  const wrapper = defineComponent({
    components: { NameStep },
    setup() {
      return { model }
    },
    template: `<NameStep v-model="model" :index="1" :is-completed="() => false" />`
  })
  render(wrapper, {
    global: { provide: { [wizardContextProvider as symbol]: context } }
  })
  return { model, navigation }
}

async function enterName(name: string) {
  const input = screen.getByRole('textbox', { name: /Configuration name/ })
  await waitFor(() => expect(input).not.toHaveValue(''))
  await userEvent.clear(input)
  await userEvent.type(input, name)
}

async function clickNext() {
  await userEvent.click(screen.getByRole('button', { name: /next step/i }))
}

test('the name suggested is the slot after the highest one in use', async () => {
  serveExisting(['alert_config_1', 'alert_config_4', 'other'])
  const { model } = renderStep()

  await waitFor(() => expect(model.value.configurationName).toBe('alert_config_5'))
})

test('the first slot is suggested when the names in use cannot be loaded', async () => {
  serveListError()
  const { model } = renderStep()

  await waitFor(() => expect(model.value.configurationName).toBe('alert_config_1'))
})

test('a malformed name blocks navigation with the format error', async () => {
  serveExisting([])
  const { navigation } = renderStep()
  await enterName('5xx rate too high')

  await clickNext()

  expect(
    await screen.findByText(
      'The name must only consist of letters, digits, dash and underscore and it must start with a letter or underscore.'
    )
  ).toBeVisible()
  expect(navigation.next).not.toHaveBeenCalled()
})

test('a name in use blocks navigation', async () => {
  serveExisting(['latency_too_high'])
  const { navigation } = renderStep()
  await enterName('latency_too_high')

  await clickNext()

  expect(
    await screen.findByText(
      'A configuration with this name already exists. Choose a different name.'
    )
  ).toBeVisible()
  expect(navigation.next).not.toHaveBeenCalled()
})

test('navigation is blocked when the names in use cannot be checked', async () => {
  serveExisting([])
  const { navigation } = renderStep()
  await enterName('latency_too_high')
  serveListError()

  await clickNext()

  expect(
    await screen.findByText('Failed to validate the configuration name. Please try again.')
  ).toBeVisible()
  expect(navigation.next).not.toHaveBeenCalled()
})

test('a free, well-formed name continues to the next step', async () => {
  serveExisting(['other'])
  const { model, navigation } = renderStep()
  await enterName('latency_too_high')

  await clickNext()

  await waitFor(() => expect(navigation.next).toHaveBeenCalled())
  expect(model.value.configurationName).toBe('latency_too_high')
})
