/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { userEvent } from '@testing-library/user-event'
import { render, screen, waitFor, within } from '@testing-library/vue'
import type * as FormSpec from 'cmk-shared-typing/typescript/vue_formspec_components'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'

import FormReadonly from '@/form/FormReadonly.vue'

import { registerDataBackendFormComponents } from '@/data-backend/registerFormComponents'

import { renderForm } from '../form/components/cmk-form-helper'

registerDataBackendFormComponents()

const server = useMswServer()

const CENTRAL = 'encoded-central'
const DISABLED = 'encoded-disabled'
const ADDRESS_TITLE = 'Address this site connects to the central data backend from'

function dictionaryElement(name: string, parameterForm: FormSpec.FormSpec, defaultValue: unknown) {
  return {
    name,
    required: true,
    group: null,
    default_value: defaultValue,
    render_only: false,
    parameter_form: parameterForm
  }
}

const telemetryLocationChoice: FormSpec.SingleChoice = {
  type: 'single_choice',
  title: 'OpenTelemetry metrics',
  help: '',
  validators: [],
  elements: [
    { name: CENTRAL, title: 'Central data backend' },
    { name: DISABLED, title: 'Disabled' }
  ],
  no_elements_text: null,
  frozen: false,
  label: null,
  input_hint: null
}

const features: FormSpec.Dictionary = {
  type: 'dictionary',
  title: 'Data backend used by each feature',
  help: '',
  validators: [],
  elements: [dictionaryElement('telemetry', telemetryLocationChoice, DISABLED)],
  groups: [],
  no_elements_text: '',
  additional_static_elements: null
}

const address: FormSpec.String = {
  type: 'string',
  title: ADDRESS_TITLE,
  help: '',
  validators: [],
  label: null,
  input_hint: null,
  field_size: 'medium',
  autocompleter: null
}

const spec: FormSpec.DataBackendSettings = {
  type: 'data_backend_settings',
  title: 'Data backend',
  help: '',
  validators: [],
  elements: [
    dictionaryElement('features', features, { telemetry: DISABLED }),
    dictionaryElement('address_seen_by_central', address, '')
  ],
  groups: [],
  no_elements_text: '',
  additional_static_elements: null,
  central_location: CENTRAL,
  connection_test_site_id: null,
  value_scope: null
}
const remoteSpec: FormSpec.DataBackendSettings = { ...spec, connection_test_site_id: 'remote1' }
const globalSpec: FormSpec.DataBackendSettings = { ...spec, value_scope: { type: 'global' } }

function renderSettings(
  backendValidation: FormSpec.ValidationMessage[],
  formSpec = globalSpec,
  telemetry = DISABLED
): ReturnType<typeof renderForm> {
  return renderForm({ spec: formSpec, data: { features: { telemetry } }, backendValidation })
}

test('shows the address only while a feature uses the central data backend', async () => {
  await renderSettings([], spec)
  expect(screen.queryByRole('textbox', { name: ADDRESS_TITLE })).toBeNull()

  await userEvent.click(screen.getByRole('combobox', { name: 'OpenTelemetry metrics' }))
  await userEvent.click(screen.getByRole('option', { name: 'Central data backend' }))

  expect(await screen.findByRole('textbox', { name: ADDRESS_TITLE })).toBeVisible()
})

test('shows the backend validation of the address at the address', async () => {
  await renderForm({
    spec,
    data: { features: { telemetry: CENTRAL }, address_seen_by_central: '' },
    backendValidation: [
      { location: ['address_seen_by_central'], message: 'Address missing', replacement_value: '' }
    ]
  })

  expect(screen.getByRole('group', { name: ADDRESS_TITLE })).toHaveTextContent('Address missing')
})

test.each([
  { location: DISABLED, shownAddresses: 0 },
  { location: CENTRAL, shownAddresses: 1 }
])(
  'readonly view shows the address only while a feature uses the central data backend ($location)',
  ({ location, shownAddresses }) => {
    render(FormReadonly, {
      props: {
        spec,
        data: { features: { telemetry: location }, address_seen_by_central: '10.0.0.2' },
        backendValidation: []
      }
    })

    expect(screen.queryAllByText('10.0.0.2')).toHaveLength(shownAddresses)
  }
)

test('the connection test sends the settings as entered', async () => {
  let requestBody: unknown
  server.use(
    restApiHttp.post(
      '/domain-types/data_backend/actions/test_central_connection/invoke',
      async ({ request, response }) => {
        requestBody = await request.json()
        return response(200).json({ running: false, phases: [] })
      }
    ),
    restApiHttp.get(
      '/domain-types/data_backend/actions/show_central_connection_test/invoke',
      ({ response }) => response(200).json({ running: false, phases: [] })
    )
  )
  await renderForm({
    spec: remoteSpec,
    data: { features: { telemetry: CENTRAL }, address_seen_by_central: '10.0.0.2' },
    backendValidation: []
  })

  await userEvent.type(screen.getByRole('textbox', { name: ADDRESS_TITLE }), '0')
  await userEvent.click(screen.getByRole('button', { name: 'Test connection' }))

  await waitFor(() =>
    expect(requestBody).toEqual({
      site_id: 'remote1',
      centrally_located_features: ['telemetry'],
      address_seen_by_central: '10.0.0.20',
      allow_restart: false
    })
  )
})

const ACCEPT_THESE_IMPLIED_CHANGES = 'Accept these implied changes'
const BOX_WARNING =
  'The configured settings require additional changes so that the saved configuration is functional.'
const REFUSAL_MESSAGE = 'Accept the implied changes to save.'
const DISABLED_TELEMETRY_OF_REMOTE1: FormSpec.DataBackendImpliedChange = {
  identity: 'feature_disabled:remote1:telemetry',
  text: 'Site remote1: "OpenTelemetry metrics" is set from "Central data backend" to "Disabled".',
  new: false
}
const DISABLED_TELEMETRY_OF_REMOTE2: FormSpec.DataBackendImpliedChange = {
  identity: 'feature_disabled:remote2:telemetry',
  text: 'Site remote2: "OpenTelemetry metrics" is set from "Central data backend" to "Disabled".',
  new: false
}

function refusal(impliedChanges: FormSpec.DataBackendImpliedChange[]): FormSpec.ValidationMessage {
  return {
    location: ['implied_changes_acceptance'],
    message: REFUSAL_MESSAGE,
    replacement_value: { implied_changes: impliedChanges, accepted: false }
  }
}

function acceptTheseImpliedChanges(): HTMLElement {
  return screen.getByRole('checkbox', { name: ACCEPT_THESE_IMPLIED_CHANGES })
}

function shownLines(): Array<string | undefined> {
  return screen.getAllByRole('listitem').map((line) => line.textContent?.trim())
}

function markedNew(): boolean[] {
  return screen.getAllByRole('listitem').map((line) => within(line).queryByText('New') !== null)
}

test('the settings still render when a save is refused for acceptance', async () => {
  await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

  expect(screen.getByRole('combobox', { name: 'OpenTelemetry metrics' })).toBeVisible()
})

test.each([
  { lines: [DISABLED_TELEMETRY_OF_REMOTE1], heading: 'Saving also makes 1 implied change' },
  {
    lines: [DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2],
    heading: 'Saving also makes 2 implied changes'
  }
])('the box is headed by the number of implied changes ($heading)', async ({ lines, heading }) => {
  await renderSettings([refusal(lines)])

  expect(screen.getByRole('heading', { name: heading })).toBeVisible()
  expect(screen.getByRole('group', { name: heading })).toBeVisible()
})

test('"Accept these implied changes" is described by the implied changes it accepts', async () => {
  await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

  expect(acceptTheseImpliedChanges()).toHaveAccessibleDescription(
    expect.stringContaining(DISABLED_TELEMETRY_OF_REMOTE1.text)
  )
})

test('every refusal lists its implied changes', async () => {
  const { rerender } = await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

  await rerender({
    backendValidation: [refusal([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])]
  })

  expect(shownLines()).toEqual([
    DISABLED_TELEMETRY_OF_REMOTE1.text,
    DISABLED_TELEMETRY_OF_REMOTE2.text
  ])
})

test('a new refusal unchecks "Accept these implied changes"', async () => {
  const { rerender } = await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
  await userEvent.click(acceptTheseImpliedChanges())

  await rerender({
    backendValidation: [refusal([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])]
  })

  expect(acceptTheseImpliedChanges()).not.toBeChecked()
})

test('a refusal shows its message at "Accept these implied changes"', async () => {
  await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

  expect(screen.getByText(REFUSAL_MESSAGE)).toBeVisible()
})

test('checking "Accept these implied changes" accepts exactly the implied changes shown', async () => {
  const { getCurrentData } = await renderSettings([
    refusal([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
  ])

  await userEvent.click(acceptTheseImpliedChanges())

  expect(JSON.parse(getCurrentData()!)).toMatchObject({
    implied_changes_acceptance: {
      implied_changes: [DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2],
      accepted: true
    }
  })
})

test('marks the implied changes the server reports as new', async () => {
  await renderSettings([
    refusal([DISABLED_TELEMETRY_OF_REMOTE1, { ...DISABLED_TELEMETRY_OF_REMOTE2, new: true }])
  ])

  expect(markedNew()).toEqual([false, true])
})

const SHOW_IMPLIED_CHANGES = '/domain-types/data_backend/actions/show_implied_changes/invoke'

function answering(impliedChanges: FormSpec.DataBackendImpliedChange[]): void {
  server.use(
    restApiHttp.post(SHOW_IMPLIED_CHANGES, ({ response }) =>
      response(200).json({ implied_changes: impliedChanges })
    )
  )
}

// Holds the reply back until released; resolves with the release once the form asked
function replyingOnRelease(reply: () => Response): Promise<() => void> {
  return new Promise((asked) => {
    server.use(
      restApiHttp.post(SHOW_IMPLIED_CHANGES, async ({ response }) => {
        await new Promise<void>((release) => asked(release))
        return response.untyped(reply())
      })
    )
  })
}

// The form asks once the admin pauses editing, which takes no time on fake timers
const pauseEditing = () => vi.runOnlyPendingTimersAsync()

async function locateTelemetry(location: string): Promise<void> {
  await userEvent.click(screen.getByRole('combobox', { name: 'OpenTelemetry metrics' }))
  await userEvent.click(screen.getByRole('option', { name: location }))
  await pauseEditing()
}

describe('while the admin edits', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))
  afterEach(() => void vi.useRealTimers())

  test('the box appears unchecked and without marks once an edit implies changes', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1])
    await renderSettings([])

    await locateTelemetry('Central data backend')

    expect(await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE1.text)).toBeVisible()
    expect(acceptTheseImpliedChanges()).not.toBeChecked()
    expect(screen.queryByText('New')).toBeNull()
  })

  test('the box shows the implied changes of the edited value in the value scope', async () => {
    server.use(
      restApiHttp.post(SHOW_IMPLIED_CHANGES, async ({ request, response }) => {
        const { scope, value } = await request.json()
        const implies =
          scope.type === 'site' &&
          scope.site_id === 'remote1' &&
          (value as Record<string, unknown>)['address_seen_by_central'] === '10.0.0.2'
        return response(200).json({
          implied_changes: implies ? [DISABLED_TELEMETRY_OF_REMOTE2] : []
        })
      })
    )
    const siteSpec = { ...spec, value_scope: { type: 'site', site_id: 'remote1' } } as const
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])], siteSpec, CENTRAL)

    await userEvent.type(screen.getByRole('textbox', { name: ADDRESS_TITLE }), '10.0.0.2')
    await pauseEditing()

    await waitFor(() => expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE2.text]))
  })

  test('the box keeps its lines while the admin types', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])], globalSpec, CENTRAL)
    const slowTypist = userEvent.setup({ delay: 100, advanceTimers: vi.advanceTimersByTimeAsync })

    await slowTypist.type(screen.getByRole('textbox', { name: ADDRESS_TITLE }), '10.0.0.2')

    expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE1.text])
  })

  test('the box disappears once an edit implies no changes', async () => {
    answering([])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

    await locateTelemetry('Central data backend')

    await waitFor(() => expect(screen.queryByRole('checkbox')).toBeNull())
  })

  test('a box that comes back after a check appears unchecked and without marks', async () => {
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await userEvent.click(acceptTheseImpliedChanges())
    answering([])
    await locateTelemetry('Central data backend')
    await waitFor(() => expect(screen.queryByRole('checkbox')).toBeNull())
    answering([DISABLED_TELEMETRY_OF_REMOTE2])

    await locateTelemetry('Disabled')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(acceptTheseImpliedChanges()).not.toBeChecked()
    expect(markedNew()).toEqual([false])
  })

  test('a line that appears after a check unchecks "Accept these implied changes"', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await userEvent.click(acceptTheseImpliedChanges())

    await locateTelemetry('Central data backend')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(acceptTheseImpliedChanges()).not.toBeChecked()
  })

  test('only a line that appears after a check is marked "New"', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await userEvent.click(acceptTheseImpliedChanges())

    await locateTelemetry('Central data backend')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(markedNew()).toEqual([false, true])
  })

  test('a line that no longer applies keeps "Accept these implied changes" checked', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])])
    await userEvent.click(acceptTheseImpliedChanges())

    await locateTelemetry('Central data backend')

    await waitFor(() => expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE1.text]))
    expect(acceptTheseImpliedChanges()).toBeChecked()
  })

  test('a line that comes back after a check is marked "New"', async () => {
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])])
    await userEvent.click(acceptTheseImpliedChanges())
    answering([DISABLED_TELEMETRY_OF_REMOTE1])
    await locateTelemetry('Central data backend')
    await waitFor(() => expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE1.text]))
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])

    await locateTelemetry('Disabled')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(markedNew()).toEqual([false, true])
  })

  test('a line that appears while unchecked is not marked "New"', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

    await locateTelemetry('Central data backend')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(markedNew()).toEqual([false, false])
  })

  test('the "New" marks of a refused save stay when a line goes', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([
      refusal([DISABLED_TELEMETRY_OF_REMOTE1, { ...DISABLED_TELEMETRY_OF_REMOTE2, new: true }])
    ])

    await locateTelemetry('Central data backend')

    await waitFor(() => expect(screen.queryByText(DISABLED_TELEMETRY_OF_REMOTE1.text)).toBeNull())
    expect(markedNew()).toEqual([true])
  })

  test('the "New" marks of a refused save stay when a line appears', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([{ ...DISABLED_TELEMETRY_OF_REMOTE1, new: true }])])

    await locateTelemetry('Central data backend')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(markedNew()).toEqual([true, false])
  })

  test('checking "Accept these implied changes" clears the "New" marks', async () => {
    await renderSettings([
      refusal([DISABLED_TELEMETRY_OF_REMOTE1, { ...DISABLED_TELEMETRY_OF_REMOTE2, new: true }])
    ])

    await userEvent.click(acceptTheseImpliedChanges())

    expect(markedNew()).toEqual([false, false])
  })

  test('an edit with the same implied changes keeps "Accept these implied changes" checked', async () => {
    const otherCause = { ...DISABLED_TELEMETRY_OF_REMOTE1, text: 'Site remote1: another cause.' }
    answering([otherCause])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await userEvent.click(acceptTheseImpliedChanges())

    await locateTelemetry('Central data backend')

    await screen.findByText(otherCause.text)
    expect(acceptTheseImpliedChanges()).toBeChecked()
  })

  test('the refusal stays at "Accept these implied changes" while the box updates', async () => {
    answering([DISABLED_TELEMETRY_OF_REMOTE1, DISABLED_TELEMETRY_OF_REMOTE2])
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

    await locateTelemetry('Central data backend')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(screen.getByText(REFUSAL_MESSAGE)).toBeVisible()
  })

  test('the refusal goes with the box', async () => {
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    answering([])
    await locateTelemetry('Central data backend')
    await waitFor(() => expect(screen.queryByRole('checkbox')).toBeNull())
    answering([DISABLED_TELEMETRY_OF_REMOTE2])

    await locateTelemetry('Disabled')

    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)
    expect(screen.queryByText(REFUSAL_MESSAGE)).toBeNull()
  })

  test('checking "Accept these implied changes" clears the refusal', async () => {
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])

    await userEvent.click(acceptTheseImpliedChanges())

    expect(screen.queryByText(REFUSAL_MESSAGE)).toBeNull()
  })

  test('the answer to an earlier edit leaves the box as it is', async () => {
    const earlierAsked = replyingOnRelease(() =>
      HttpResponse.json({ implied_changes: [DISABLED_TELEMETRY_OF_REMOTE1] })
    )
    await renderSettings([])
    await locateTelemetry('Central data backend')
    const releaseEarlierAnswer = await earlierAsked
    answering([DISABLED_TELEMETRY_OF_REMOTE2])
    await locateTelemetry('Disabled')
    await screen.findByText(DISABLED_TELEMETRY_OF_REMOTE2.text)

    releaseEarlierAnswer()
    await pauseEditing()

    expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE2.text])
  })

  test('focus moves on to the settings when the box goes from under it', async () => {
    const asked = replyingOnRelease(() => HttpResponse.json({ implied_changes: [] }))
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await locateTelemetry('Central data backend')
    const release = await asked
    acceptTheseImpliedChanges().focus()

    release()
    await pauseEditing()

    await waitFor(() => {
      expect(screen.queryByRole('checkbox')).toBeNull()
      expect(document.body).not.toHaveFocus()
    })
    await userEvent.tab()
    expect(screen.getByRole('combobox', { name: 'OpenTelemetry metrics' })).toHaveFocus()
  })

  test('an answer that arrives after the form is left changes no data', async () => {
    const asked = replyingOnRelease(() =>
      HttpResponse.json({ implied_changes: [DISABLED_TELEMETRY_OF_REMOTE1] })
    )
    const data = { features: { telemetry: DISABLED } }
    const { unmount } = await renderForm({ spec: globalSpec, data, backendValidation: [] })
    await locateTelemetry('Central data backend')
    const release = await asked
    unmount()

    release()
    await pauseEditing()

    expect(data).not.toHaveProperty('implied_changes_acceptance')
  })

  test.each([
    { failure: 'an invalid value', reply: () => HttpResponse.json({}, { status: 422 }) },
    { failure: 'a failed request', reply: () => HttpResponse.error() }
  ])('the box stays as it is and shows no error after $failure', async ({ reply }) => {
    const asked = replyingOnRelease(reply)
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])])
    await locateTelemetry('Central data backend')
    const release = await asked

    release()
    await pauseEditing()

    expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE1.text])
    expect(screen.getAllByRole('alert').map((alert) => alert.textContent)).toEqual([
      expect.stringContaining(BOX_WARNING),
      expect.stringContaining(REFUSAL_MESSAGE)
    ])
  })

  test.each([
    { trigger: 'on load', formSpec: globalSpec, act: async () => {} },
    { trigger: 'without a value scope', formSpec: spec, act: () => locateTelemetry('Disabled') },
    {
      trigger: 'for a check',
      formSpec: globalSpec,
      act: () => userEvent.click(acceptTheseImpliedChanges())
    }
  ])('the box stays as the refused save left it $trigger', async ({ formSpec, act }) => {
    answering([DISABLED_TELEMETRY_OF_REMOTE2])
    // Without an address, its element fills in its default while it mounts
    await renderSettings([refusal([DISABLED_TELEMETRY_OF_REMOTE1])], formSpec, CENTRAL)

    await act()
    await pauseEditing()

    expect(shownLines()).toEqual([DISABLED_TELEMETRY_OF_REMOTE1.text])
  })
})
