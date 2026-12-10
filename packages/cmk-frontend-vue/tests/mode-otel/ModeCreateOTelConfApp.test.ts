/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
// eslint-disable-next-line no-restricted-imports -- pre-existing violation: type these handlers, never copy this line
import { HttpResponse, http } from 'msw'

import ModeCreateOTelConfApp from '@/mode-otel/ModeCreateOTelConfApp.vue'
import { _resetCaches } from '@/mode-otel/otel-configuration-steps/ConfigureGeneralProperties.vue'

import {
  VALIDATE_HOST_NAME_TEMPLATE_URL,
  hostNameTemplateRefusal
} from './hostNameTemplateResponses'

const API_BASE = `${location.protocol}//${location.host}/api/internal`

const server = useMswServer()

/**
 * Answer every collection the wizard loads on mount with an empty list. No sites
 * means `siteId` stays null, so step 1's validation fails - the deterministic way
 * to make an overview-mode save bail out before running any post-save action.
 */
function serveEmptyCollections() {
  server.use(
    http.get(`${API_BASE}/domain-types/site_connection/collections/all`, () =>
      HttpResponse.json({ value: [] })
    ),
    http.get(`${API_BASE}/domain-types/otel_collector_config_receivers/collections/all`, () =>
      HttpResponse.json({ value: [] })
    ),
    http.get(`${API_BASE}/domain-types/otel_collector_config_prom_scrape/collections/all`, () =>
      HttpResponse.json({ value: [] })
    ),
    http.get(
      `${API_BASE}/domain-types/passwordstore_password/collections/:entity_type_specifier`,
      () => HttpResponse.json({ value: [] })
    ),
    restApiHttp.post(VALIDATE_HOST_NAME_TEMPLATE_URL, ({ response }) => response(204).empty())
  )
}

/** The local site, which step 1 selects, so the general properties are valid. */
function serveLocalSite() {
  server.use(
    http.get(`${API_BASE}/domain-types/site_connection/collections/all`, () =>
      HttpResponse.json({ value: [{ id: 'local', title: 'Local Site', extensions: {} }] })
    )
  )
}

function serveTemplateRefusal(reason: string) {
  server.use(
    restApiHttp.post(VALIDATE_HOST_NAME_TEMPLATE_URL, ({ response }) =>
      response.untyped(hostNameTemplateRefusal(reason))
    )
  )
}

const VALIDATION_ERROR = 'The form still contains invalid data. Please correct them and try again.'

const PROPS = {
  no_auth_allowed: true,
  endpoint_config_allowed: true,
  encryption_allowed: true,
  event_console_allowed: true,
  collector_activation_allowed: true,
  data_backend_allowed: true,
  may_create_password: true,
  activate_changes_url: 'wato.py?mode=changelog',
  grpc_default_port: 4317,
  http_default_port: 4318,
  telemetry_services_ruleset: 'telemetry_disabled_sections',
  telemetry_service_names: { generic: 'generic', red: 'red', azure: 'azure' },
  dcd_connection_label: 'cmk/telemetry_metrics/dcd_connection'
}

function clickModeToggle(mode: 'Guided' | 'Overview') {
  return fireEvent.click(screen.getByRole('button', { name: `Toggle ${mode}` }))
}

/** Guided mode shows only the current step's Next button. */
function clickNext() {
  return fireEvent.click(screen.getByRole('button', { name: /Next step/ }))
}

/**
 * Step 1 is only valid once it has loaded the sites, selected the local one and suggested a
 * configuration name.
 */
async function waitForGeneralProperties() {
  await waitFor(() =>
    expect(screen.getByRole('combobox', { name: /Site selection/ })).toHaveTextContent('Local Site')
  )
  await waitFor(() =>
    expect(screen.getByRole('textbox', { name: /Configuration name/ })).not.toHaveValue('')
  )
}

async function expectActiveStep(heading: string) {
  await waitFor(() =>
    expect(screen.getByText(heading).closest('li')?.getAttribute('aria-current')).toBe('step')
  )
}

function clickSave() {
  return fireEvent.click(screen.getByRole('button', { name: /Save OpenTelemetry configuration/ }))
}

describe('ModeCreateOTelConfApp', () => {
  afterEach(() => {
    cleanup()
    _resetCaches()
  })

  test('surfaces the validation error when an overview-mode save fails', async () => {
    serveEmptyCollections()
    render(ModeCreateOTelConfApp, { props: PROPS })

    await clickModeToggle('Overview')
    await clickSave()

    await waitFor(() => expect(screen.getByText(VALIDATION_ERROR)).toBeInTheDocument())
  })

  test('an overview-mode save stops at a refused host name template', async () => {
    // Every other step is valid, so only the template can stop the save.
    serveEmptyCollections()
    serveLocalSite()
    serveTemplateRefusal('The host name template must reference at least one attribute.')
    render(ModeCreateOTelConfApp, { props: PROPS })
    await waitForGeneralProperties()

    await clickModeToggle('Overview')
    await clickSave()

    await waitFor(() => expect(screen.getByText(VALIDATION_ERROR)).toBeInTheDocument())
    expect(
      screen.getByText('The host name template must reference at least one attribute.')
    ).toBeInTheDocument()
  })

  test('a refused host name template keeps guided mode at its step', async () => {
    serveEmptyCollections()
    serveLocalSite()
    serveTemplateRefusal('The host name template must reference at least one attribute.')
    render(ModeCreateOTelConfApp, { props: PROPS })
    await waitForGeneralProperties()

    await clickNext()
    await expectActiveStep('Configure OpenTelemetry Collector')
    await clickNext()
    await expectActiveStep('Choose how hosts and services are created')
    await clickNext()

    expect(
      await screen.findByText('The host name template must reference at least one attribute.')
    ).toBeInTheDocument()
    await expectActiveStep('Choose how hosts and services are created')
  })

  test('drops the validation error when switching back to guided mode', async () => {
    serveEmptyCollections()
    render(ModeCreateOTelConfApp, { props: PROPS })

    await clickModeToggle('Overview')
    await clickSave()
    await waitFor(() => expect(screen.getByText(VALIDATION_ERROR)).toBeInTheDocument())

    await clickModeToggle('Guided')

    // Guided mode keeps every step's actions slot mounted inside a collapsed
    // CmkCollapsible (v-show), so a stale alert would still be queryable here.
    expect(screen.queryByText(VALIDATION_ERROR)).not.toBeInTheDocument()
  })
})
