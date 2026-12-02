/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
// The wizard in edit mode: it loads the stored service, shows it, and writes it back through
// the update endpoint. In create mode, it can go on to add an alert once the service is created.
// The endpoints are stubbed at the network boundary (MSW).
import { userEvent } from '@testing-library/user-event'
import { cleanup, render, screen, waitFor, within } from '@testing-library/vue'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
// eslint-disable-next-line no-restricted-imports -- pre-existing violation: type these handlers, never copy this line
import { HttpResponse, http } from 'msw'
import { afterEach, beforeEach, expect, test } from 'vitest'

import { resetGlobalTimeState } from '@/graphing/GlobalTimePicker/globalTimeState'
import CustomServicesWizardApp from '@/mode-custom-services/CustomServicesWizardApp.vue'

const API_BASE = `${location.protocol}//${location.host}/api/internal`
const OBJECT_URL = `${API_BASE}/objects/custom_service/http_duration_on_web01`
const LIST_URL = `${API_BASE}/domain-types/custom_service/collections/all`
const AUTOCOMPLETE_URL = `${API_BASE}/objects/autocomplete/:ident`
const METRIC_NAMES_URL = `${API_BASE}/domain-types/telemetry_metrics/actions/names_with_types/invoke`
const GRAPH_DATA_URL = `${API_BASE}/domain-types/custom_graph/actions/fetch_data/invoke`
const TEMPLATE_ATTRIBUTES_URL = `${API_BASE}/domain-types/custom_service/actions/template_attributes/invoke`
const RESOLVE_URL = `${API_BASE}/domain-types/custom_service/actions/resolve_host_name_template/invoke`
const OPENTELEMETRY_DATA_URL = `${API_BASE}/domain-types/custom_service/actions/opentelemetry_data/invoke`
const RESOLVE_SERVICES_URL = `${API_BASE}/domain-types/custom_service/actions/resolve_services/invoke`

const STORED_EXTENSIONS = {
  host_assignment: { mode: 'explicit_host', host_name: 'web01' },
  configuration: {
    metric_name: 'otel.http.duration',
    service_name_template: 'HTTP duration',
    consolidation: { type: 'sum', function: 'sum_rate', lookback_seconds: 300 }
  }
}

// Step 1's filter editor materialises the "matches everything" filter as soon as it renders, so
// a service stored without one is written back carrying the empty AND. The endpoint reports that
// one as omitted again, so the round trip loses nothing.
const WRITTEN_EXTENSIONS = {
  ...STORED_EXTENSIONS,
  configuration: {
    ...STORED_EXTENSIONS.configuration,
    attribute_filter: { type: 'and', conjuncts: [] }
  }
}

let updateRequests = 0
let createRequests = 0
let templateAttributesRequests = 0
let lastBody: unknown = null
let lastIfMatch: string | null = null

const server = useMswServer(
  http.get(OBJECT_URL, () =>
    HttpResponse.json(
      {
        domainType: 'custom_service',
        id: 'http_duration_on_web01',
        title: 'HTTP duration',
        extensions: STORED_EXTENSIONS
      },
      { headers: { ETag: 'etag-1' } }
    )
  ),
  http.put(OBJECT_URL, async ({ request }) => {
    updateRequests += 1
    lastBody = await request.json()
    lastIfMatch = request.headers.get('If-Match')
    return HttpResponse.json({
      domainType: 'custom_service',
      id: 'http_duration_on_web01',
      title: 'HTTP duration',
      extensions: STORED_EXTENSIONS
    })
  }),
  http.get(LIST_URL, () =>
    HttpResponse.json({
      value: [{ id: 'http_duration_on_web01', domainType: 'custom_service' }]
    })
  ),
  http.post(LIST_URL, async ({ request }) => {
    createRequests += 1
    lastBody = await request.json()
    return HttpResponse.json({
      domainType: 'custom_service',
      id: 'custom_service_2',
      title: 'otel.http.duration'
    })
  }),
  http.post(AUTOCOMPLETE_URL, () =>
    HttpResponse.json({ choices: [{ id: 'web01', value: 'web01' }] })
  ),
  http.post(METRIC_NAMES_URL, () =>
    HttpResponse.json({ choices: [{ name: 'otel.http.duration', types: ['sum'] }] })
  ),
  http.post(TEMPLATE_ATTRIBUTES_URL, () => {
    templateAttributesRequests += 1
    return HttpResponse.json({ availability: 'available', attributes: [], truncated: false })
  }),
  http.post(RESOLVE_URL, () =>
    HttpResponse.json({
      matching_hosts: ['cart'],
      unmatched_host_names: [],
      hidden_match_count: 0,
      truncated: false,
      sites_without_data: [],
      creatable_folders: [{ path: '/', title: 'Main' }],
      host_creation_refusal: null
    })
  ),
  http.post(GRAPH_DATA_URL, () =>
    HttpResponse.json({
      time_range: { start: 0, end: 3600, step: 60 },
      metrics: [],
      group_titles: [],
      horizontal_lines: [],
      warnings: [],
      errors: [],
      internal: '{"graphs":[]}'
    })
  ),
  http.post(RESOLVE_SERVICES_URL, () =>
    HttpResponse.json({
      services: [],
      total: 0,
      clashes: [],
      sites_without_data: [],
      appended_attributes: { all_attributes: true, attributes: [] },
      complete: true
    })
  ),
  http.post(OPENTELEMETRY_DATA_URL, () => HttpResponse.json({ hosts: [] }))
)

beforeEach(() => {
  resetGlobalTimeState()
})

afterEach(() => {
  cleanup()
  resetGlobalTimeState()
  updateRequests = 0
  createRequests = 0
  templateAttributesRequests = 0
  lastBody = null
  lastIfMatch = null
  window.history.replaceState(null, '', window.location.pathname)
})

function renderWizard(
  configurationName: string | null = 'http_duration_on_web01',
  createAlertUrl: string | null = null
) {
  return render(CustomServicesWizardApp, {
    props: {
      activate_changes_url: 'wato.py?mode=changelog',
      configuration_name: configurationName,
      create_alert_url: createAlertUrl,
      time_picker: {
        custom_time_ranges: [],
        default_time_range: 4 * 3600,
        server_time_zone: 'UTC',
        first_day_of_week: null,
        refresh: {
          interval_seconds: null,
          interval_choices_seconds: [30, 60],
          starts_live: true,
          reloads_page_content: false
        }
      }
    },
    global: { stubs: { TimeSeriesGraph: true } }
  })
}

async function expectActiveStep(heading: string): Promise<void> {
  await waitFor(() =>
    expect(screen.getByText(heading).closest('li')?.getAttribute('aria-current')).toBe('step')
  )
}

async function goToHostStep(): Promise<void> {
  await expectActiveStep('Define metric')
  await userEvent.click(await screen.findByRole('button', { name: 'Next step' }))
  await expectActiveStep('Assign to host')
}

// A fragment, as jsdom only follows those, so the page the wizard went on to shows in the hash.
const CREATE_ALERT_URL = '#create_otel_alert'
const ALERT_WIZARD_OPENED = new RegExp(`^${CREATE_ALERT_URL}\\?`)

function renderNewServiceWizard(createAlertUrl: string | null = CREATE_ALERT_URL) {
  return renderWizard(null, createAlertUrl)
}

// Takes the suggested configuration name, picks the metric and assigns the service to web01.
async function goToHostStepOfNewService(): Promise<void> {
  await expectActiveStep('Set configuration properties')
  const nameInput = await screen.findByRole('textbox', { name: /Configuration name/ })
  await waitFor(() => expect(nameInput).not.toHaveValue(''))
  await userEvent.click(screen.getByRole('button', { name: 'Next step' }))
  await expectActiveStep('Define metric')
  await userEvent.click(await screen.findByRole('combobox', { name: 'Metric name' }))
  await userEvent.click(await screen.findByText('otel.http.duration (sum)'))
  await userEvent.click(await screen.findByRole('button', { name: 'Next step' }))
  await expectActiveStep('Assign to host')
  const hostSelect = await screen.findByRole('combobox', { name: /^Select host/ })
  await waitFor(() => expect(hostSelect).toBeEnabled())
  void userEvent.click(hostSelect)
  await userEvent.click(await screen.findByRole('option', { name: 'web01' }))
}

test('a completed metric step sums up the query', async () => {
  renderNewServiceWizard()
  await goToHostStepOfNewService()

  const metricStep = screen.getByText('Define metric').closest('li')!
  await waitFor(() =>
    expect(
      within(metricStep)
        .getAllByRole('term')
        .map((term) => term.textContent)
    ).toEqual(['Metric', 'Consolidation'])
  )
  expect(within(metricStep).getAllByRole('definition')[0]).toHaveTextContent('otel.http.duration')
})

test('starts at the metric step without the configuration name step', async () => {
  renderWizard()

  await expectActiveStep('Define metric')
  expect(screen.queryByText('Set configuration properties')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Previous step' })).toBeNull()
})

test('shows the stored service name, editable', async () => {
  renderWizard()
  await goToHostStep()

  const input = await screen.findByDisplayValue('HTTP duration')
  await userEvent.clear(input)
  await userEvent.type(input, 'Latency')

  expect(screen.getByDisplayValue('Latency')).toBeTruthy()
})

test('shows the stored host', async () => {
  renderWizard()
  await goToHostStep()

  expect(await screen.findAllByText('web01')).not.toHaveLength(0)
})

test('finishing writes the stored service back with the etag it was loaded with', async () => {
  renderWizard()
  await goToHostStep()

  await userEvent.click(await screen.findByRole('button', { name: 'Save & activate changes' }))

  await waitFor(() => expect(updateRequests).toBe(1))
  expect(lastIfMatch).toBe('etag-1')
  expect(lastBody).toEqual(WRITTEN_EXTENSIONS)
})

test('finishing writes the edited service name', async () => {
  renderWizard()
  await goToHostStep()
  const input = await screen.findByDisplayValue('HTTP duration')
  await userEvent.clear(input)
  await userEvent.type(input, 'Latency')

  await userEvent.click(await screen.findByRole('button', { name: 'Save & activate changes' }))

  await waitFor(() => expect(updateRequests).toBe(1))
  expect(lastBody).toEqual({
    ...WRITTEN_EXTENSIONS,
    configuration: { ...WRITTEN_EXTENSIONS.configuration, service_name_template: 'Latency' }
  })
})

test('a service that cannot be loaded shows the reason instead of the wizard', async () => {
  server.use(
    http.get(OBJECT_URL, () =>
      HttpResponse.json(
        {
          status: 404,
          title: 'Custom service not readable',
          detail: 'Its generated rule no longer exists.'
        },
        { status: 404 }
      )
    )
  )
  renderWizard()

  expect(await screen.findByText(/rule no longer exists/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Next step' })).toBeNull()
})

test('without a configuration name the wizard creates instead of saving', async () => {
  renderWizard(null)

  await expectActiveStep('Set configuration properties')
  expect(screen.queryByRole('button', { name: 'Save & activate changes' })).toBeNull()
})

const TEMPLATE_ASSIGNMENT = {
  mode: 'host_name_template',
  host_name_template: '$RESOURCE_ATTR.service.name$'
}

function serveStoredTemplateService(): void {
  server.use(
    http.get(OBJECT_URL, () =>
      HttpResponse.json(
        {
          domainType: 'custom_service',
          id: 'http_duration_on_web01',
          title: 'HTTP duration',
          extensions: { ...STORED_EXTENSIONS, host_assignment: TEMPLATE_ASSIGNMENT }
        },
        { headers: { ETag: 'etag-1' } }
      )
    )
  )
}

test('a service assigned by host name template is written back with its template', async () => {
  serveStoredTemplateService()
  renderWizard()
  await goToHostStep()

  expect(await screen.findByDisplayValue('$RESOURCE_ATTR.service.name$')).toBeTruthy()
  expect(await screen.findByText('cart')).toBeTruthy()
  await userEvent.click(await screen.findByRole('button', { name: 'Save & activate changes' }))

  await waitFor(() => expect(updateRequests).toBe(1))
  expect(lastBody).toMatchObject({ host_assignment: TEMPLATE_ASSIGNMENT })
})

test('a refused host name template is shown at the template field', async () => {
  serveStoredTemplateService()
  server.use(
    http.put(OBJECT_URL, () =>
      HttpResponse.json(
        {
          status: 400,
          title: 'Bad Request',
          detail: 'These fields have problems: body.host_assignment.host_name_template',
          fields: {
            'body.host_assignment.host_name_template.host_name_template': {
              type: 'value_error',
              loc: ['body', 'host_assignment', 'host_name_template', 'host_name_template'],
              msg: "Value error, The host name template must not start with '.'.",
              input: '.$RESOURCE_ATTR.service.name$'
            }
          }
        },
        { status: 400 }
      )
    )
  )
  renderWizard()
  await goToHostStep()
  await screen.findByText('cart')

  await userEvent.click(await screen.findByRole('button', { name: 'Save & activate changes' }))

  expect(await screen.findByText("The host name template must not start with '.'.")).toBeTruthy()
  expect(screen.queryByText(/These fields have problems/)).toBeNull()
})

test('a service assigned by host name template asks for its attributes only at the host step', async () => {
  serveStoredTemplateService()
  renderWizard()
  await expectActiveStep('Define metric')
  await new Promise((resolve) => setTimeout(resolve, 100))

  expect(templateAttributesRequests).toBe(0)

  await goToHostStep()

  await waitFor(() => expect(templateAttributesRequests).toBe(1))
})

function serveResolution(unmatchedHostNames: string[]): void {
  server.use(
    http.post(RESOLVE_URL, () =>
      HttpResponse.json({
        matching_hosts: [],
        unmatched_host_names: unmatchedHostNames,
        hidden_match_count: 0,
        truncated: false,
        sites_without_data: [],
        creatable_folders: [{ path: '/', title: 'Main' }],
        host_creation_refusal: null
      })
    )
  )
}

test('a host name template that resolves to no host name cannot be saved', async () => {
  serveStoredTemplateService()
  serveResolution([])
  renderWizard()
  await goToHostStep()

  expect(await screen.findByText(/resolves to no host name/)).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Save & activate changes' })).toBeDisabled()
})

test('a host name template that resolves only to new hosts can be saved', async () => {
  serveStoredTemplateService()
  serveResolution(['pod-cart'])
  renderWizard()
  await goToHostStep()

  expect(await screen.findByText(/New hosts/)).toHaveTextContent('pod-cart')
  expect(screen.getByRole('button', { name: 'Save & activate changes' })).toBeEnabled()
})

const NEW_HOSTS_REFUSED = {
  status: 403,
  title: 'Some hosts could not be created',
  detail: 'Sorry, the hosts in the folder Main are locked.',
  ext: { new_host_names: ['pod-cart'] }
}

async function saveStoredTemplateService(): Promise<void> {
  serveStoredTemplateService()
  renderWizard()
  await goToHostStep()
  const save = await screen.findByRole('button', { name: 'Save & activate changes' })
  await waitFor(() => expect(save).toBeEnabled())
  await userEvent.click(save)
}

test('a save that creates hosts shows the host creation while it runs', async () => {
  let answer = (): void => {}
  server.use(
    http.put(
      OBJECT_URL,
      () =>
        new Promise<Response>((resolve) => {
          answer = () => resolve(HttpResponse.json({ extensions: STORED_EXTENSIONS }))
        })
    )
  )

  serveResolution(['pod-cart'])
  await saveStoredTemplateService()

  expect(await screen.findByText('New host creation')).toBeTruthy()
  answer()
})

test('a save that creates no host shows no host creation', async () => {
  await saveStoredTemplateService()

  await waitFor(() => expect(updateRequests).toBe(1))
  expect(screen.queryByText('New host creation')).toBeNull()
})

test('a refused new host shows why the server refused it', async () => {
  server.use(http.put(OBJECT_URL, () => HttpResponse.json(NEW_HOSTS_REFUSED, { status: 403 })))

  serveResolution(['pod-cart'])
  await saveStoredTemplateService()

  expect(await screen.findByText('Sorry, the hosts in the folder Main are locked.')).toBeTruthy()
})

test('a refused new host shows no host creation', async () => {
  server.use(http.put(OBJECT_URL, () => HttpResponse.json(NEW_HOSTS_REFUSED, { status: 403 })))

  serveResolution(['pod-cart'])
  await saveStoredTemplateService()

  await screen.findByText('Sorry, the hosts in the folder Main are locked.')
  expect(screen.queryByText('New host creation')).toBeNull()
})

test('after a refused new host the save can be tried again', async () => {
  server.use(http.put(OBJECT_URL, () => HttpResponse.json(NEW_HOSTS_REFUSED, { status: 403 })))

  serveResolution(['pod-cart'])
  await saveStoredTemplateService()

  await screen.findByText('Sorry, the hosts in the folder Main are locked.')
  expect(screen.getByRole('button', { name: 'Save & activate changes' })).toBeEnabled()
})

test('a user who may not add alerts is not offered to add one', async () => {
  renderNewServiceWizard(null)
  await goToHostStepOfNewService()

  expect(await screen.findByRole('button', { name: 'Create & activate changes' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Create & add alert' })).toBeNull()
})

test('going on to add an alert creates the service, then opens the alert wizard', async () => {
  renderNewServiceWizard()
  await goToHostStepOfNewService()

  await userEvent.click(await screen.findByRole('button', { name: 'Create & add alert' }))

  await waitFor(() => expect(window.location.hash).toMatch(ALERT_WIZARD_OPENED))
  expect(createRequests).toBe(1)
})

test('the alert wizard is told which service was created', async () => {
  renderNewServiceWizard()
  await goToHostStepOfNewService()

  await userEvent.click(await screen.findByRole('button', { name: 'Create & add alert' }))

  await waitFor(() => expect(window.location.hash).toMatch(ALERT_WIZARD_OPENED))
  const { configuration_name: name } = lastBody as { configuration_name: string }
  expect(window.location.hash).toBe(
    `${CREATE_ALERT_URL}?custom_service=${encodeURIComponent(name)}`
  )
})

test('a created service cannot be created again while the next page loads', async () => {
  renderNewServiceWizard()
  await goToHostStepOfNewService()

  await userEvent.click(await screen.findByRole('button', { name: 'Create & add alert' }))

  await waitFor(() => expect(window.location.hash).toMatch(ALERT_WIZARD_OPENED))
  expect(screen.getByRole('button', { name: 'Create & add alert' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Create & activate changes' })).toBeDisabled()
})

test('a service that cannot be created stays in the wizard instead of adding an alert', async () => {
  server.use(
    http.post(LIST_URL, () =>
      HttpResponse.json(
        { status: 400, title: 'Bad Request', detail: 'The service name is in use.' },
        { status: 400 }
      )
    )
  )
  renderNewServiceWizard()
  await goToHostStepOfNewService()

  await userEvent.click(await screen.findByRole('button', { name: 'Create & add alert' }))

  expect(await screen.findByText(/The service name is in use/)).toBeTruthy()
  expect(window.location.hash).toBe('')
})

function serveClash(): void {
  server.use(
    http.post(RESOLVE_SERVICES_URL, () =>
      HttpResponse.json({
        services: [
          { host_name: 'pod-cart', service_name: 'Latency', new_host: false, clash: 'monitored' }
        ],
        total: 1,
        clashes: [
          {
            host_name: 'pod-cart',
            service_name: 'Latency',
            message: 'A service named "Latency" already exists on host "pod-cart".'
          }
        ],
        sites_without_data: [],
        appended_attributes: { all_attributes: false, attributes: [] },
        complete: true
      })
    )
  )
}

test('a service name that clashes cannot be saved', async () => {
  serveStoredTemplateService()
  serveResolution(['pod-cart'])
  serveClash()
  renderWizard()
  await goToHostStep()

  expect(await screen.findByText(/already exists on host "pod-cart"/)).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Save & activate changes' })).toBeDisabled()
})
