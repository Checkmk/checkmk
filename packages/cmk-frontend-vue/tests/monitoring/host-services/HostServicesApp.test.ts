/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, within } from '@testing-library/vue'
import type {
  MonitoringAction,
  MonitoringHostServicesApp
} from 'cmk-shared-typing/typescript/monitoring/host_services'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'

import HostServicesApp from '@/monitoring/host-services/HostServicesApp.vue'
import { CHECK_POLL_INTERVAL_MS } from '@/monitoring/shared/components/action/actions/reschedule'
import { ACTION_REFRESH_DELAY_MS } from '@/monitoring/shared/constants'

import { pastDoubleClick, userOnFakeClock } from '../shared/deferredClick'
import { layOutThePage } from '../shared/layOutThePage'
import { columnIdsUnderHeaders } from '../shared/rowLayout'

type ApiServiceEntry = components['schemas']['HostServiceEntry']
type ApiHostEntry = components['schemas']['HostEntry']

const HOSTS_PATH = '/monitor/hosts'
const EXPORT_EVENT = 'cmk-monitoring-export'

// Several tests here drive the Mode filter panel through multiple userEvent interactions.
// That's enough combined work to overrun the default 5s budget when the suite runs alongside
// CI's other workers, even though each test takes well under a second on its own. Raising it
// once for the file avoids bumping them one at a time as more filters join the funnel.
vi.setConfig({ testTimeout: 20_000 })

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let postSpy: any
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let servicesPost: any
let host: ApiHostEntry

beforeEach(() => {
  document.body.innerHTML = '<div class="titlebar"><div class="titlebar-main"></div></div>'
  postSpy = vi.spyOn(client, 'POST')
  servicesPost = vi.fn()
  host = makeApiHost()
})

afterEach(() => {
  localStorage.clear()
  window.history.replaceState(null, '', '/monitor_host_services.py')
})

function servicesResponse(
  services: ApiServiceEntry[],
  counts: { matched: number; total: number }
): unknown {
  return {
    data: {
      services,
      meta: { hostname: 'web-1', site_id: 'local', limit: 1000, ...counts }
    },
    error: undefined,
    response: new Response()
  }
}

function hostsResponse(): unknown {
  return {
    data: { hosts: [host], meta: { limit: 1, matched: 1, total: 1, fields: [] } },
    error: undefined,
    response: new Response()
  }
}

function mockServices(
  services: ApiServiceEntry[],
  counts: { matched: number; total: number } = {
    matched: services.length,
    total: services.length
  }
): void {
  postSpy.mockImplementation((path: string, init: unknown) => {
    if (path === HOSTS_PATH) {
      return Promise.resolve(hostsResponse()) as never
    }
    servicesPost(path, init)
    return Promise.resolve(servicesResponse(services, counts)) as never
  })
}

function makeApiHost(overrides: Partial<ApiHostEntry> = {}): ApiHostEntry {
  return {
    name: 'web-1',
    state: 'UP',
    is_flapping: false,
    stale: false,
    site_id: 'local',
    legacy_host_status_link: 'view.py?view_name=hoststatus&site=local&host=web-1',
    ...overrides
  }
}

function makeApiEntry(): ApiServiceEntry {
  return {
    name: 'CPU load',
    state: 'OK',
    is_flapping: false,
    stale: false,
    summary: 'OK - 15 min load: 0.5',
    last_check: 1783942710,
    last_state_change: 1783942740
  }
}

function renderApp(overrides: Partial<MonitoringHostServicesApp> = {}) {
  return render(HostServicesApp, {
    props: {
      host: 'web-1',
      site: 'local',
      host_url: 'monitor_all_hosts.py#host=web-1&site=local',
      user_id: 'cmkadmin',
      edition: 'pro',
      limit_tiers: [1000, 5000],
      unapplied_filters: [],
      dropped_filters: [],
      export_event: EXPORT_EVENT,
      ...overrides
    } satisfies MonitoringHostServicesApp
  })
}

test('shows the empty-state message once a load returns no services', async () => {
  mockServices([])
  renderApp()

  expect(await screen.findByText('No results found.')).toBeInTheDocument()
})

test('shows the loading skeleton instead of the empty-state message while loading', () => {
  mockServices([])
  renderApp()

  expect(screen.queryByText('No results found.')).not.toBeInTheDocument()
})

test('shows the total service count reported by the endpoint', async () => {
  mockServices([makeApiEntry()], { matched: 42, total: 42 })
  renderApp()

  expect(await screen.findByText('Total rows: 42')).toBeInTheDocument()
})

test('requests the row limit picked in the Show selector', async () => {
  const user = userEvent.setup()
  mockServices([makeApiEntry()])
  renderApp()

  await user.click(await screen.findByRole('combobox', { name: 'Show:' }))
  await user.click(await screen.findByRole('option', { name: '5000' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({ body: expect.objectContaining({ limit: 5000 }) })
  )
})

test('requests all services for a permitted unlimited row limit in the URL', async () => {
  window.history.replaceState(null, '', '/monitor_host_services.py?limit=all')
  mockServices([makeApiEntry()])
  renderApp({ may_ignore_hard_limit: true })

  await screen.findByText('Total rows: 1')

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({ body: expect.objectContaining({ limit: null }) })
  )
})

test('does not offer all services without the permission to ignore the hard limit', async () => {
  const user = userEvent.setup()
  mockServices([makeApiEntry()])
  renderApp()

  await user.click(await screen.findByRole('combobox', { name: 'Show:' }))

  expect(await screen.findByRole('option', { name: '5000' })).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: 'All' })).not.toBeInTheDocument()
})

test('shows no matching count while nothing narrows the services', async () => {
  mockServices([makeApiEntry()], { matched: 42, total: 42 })
  renderApp()

  expect(await screen.findByText('Total rows: 42')).toBeInTheDocument()
  expect(screen.queryByText(/Rows matching your criteria/)).not.toBeInTheDocument()
})

test('requests the services sorted by name ascending on the first click of the Service header', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('button', { name: 'Service' })

  await userEvent.click(screen.getByRole('button', { name: 'Service' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        sort: ['name:asc'],
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('requests a descending sort first for the State column', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('button', { name: 'State' })

  await userEvent.click(screen.getByRole('button', { name: 'State' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        sort: ['state:desc'],
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('requests the services matching a submitted search query', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  const input = await screen.findByPlaceholderText('Search services…')

  // Focus explicitly: CmkSplitPane's resizable layout keeps userEvent's
  // simulated click from landing focus on the input under jsdom.
  input.focus()
  await userEvent.type(input, 'CPU{Enter}')

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, q: 'CPU', fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('tells the user the empty result came from their search', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  const input = await screen.findByPlaceholderText('Search services…')
  mockServices([], { matched: 0, total: 42 })

  // Focus explicitly: CmkSplitPane's resizable layout keeps userEvent's
  // simulated click from landing focus on the input under jsdom.
  input.focus()
  await userEvent.type(input, 'nope{Enter}')

  expect(await screen.findByText('No results found for your search.')).toBeInTheDocument()
})

test('requests services whose name contains the typed filter text', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Service' }))
  const panel = screen.getByRole('group', { name: 'Filter Service' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'cpu')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: { type: 'condition', field: 'name', op: 'contains', value: 'cpu' },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('clearing the name filter restores the full, unfiltered list', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Service' }))
  let panel = screen.getByRole('group', { name: 'Filter Service' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'cpu')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  await userEvent.click(screen.getByRole('button', { name: 'Filter Service (active)' }))
  panel = screen.getByRole('group', { name: 'Filter Service' })
  await userEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('requests services whose summary contains the typed filter text', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Summary' }))
  const panel = screen.getByRole('group', { name: 'Filter Summary' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'timeout')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: { type: 'condition', field: 'summary', op: 'contains', value: 'timeout' },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('clearing the summary filter restores the full, unfiltered list', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Summary' }))
  let panel = screen.getByRole('group', { name: 'Filter Summary' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'timeout')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  await userEvent.click(screen.getByRole('button', { name: 'Filter Summary (active)' }))
  panel = screen.getByRole('group', { name: 'Filter Summary' })
  await userEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('requests services that are not acknowledged and not in downtime', async () => {
  mockServices([makeApiEntry()])
  renderApp({ show_indicators: true })

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State' }))
  const panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(
    within(within(panel).getByRole('group', { name: 'Acknowledged' })).getByRole('button', {
      name: 'Toggle No'
    })
  )
  await userEvent.click(
    within(within(panel).getByRole('group', { name: 'In downtime' })).getByRole('button', {
      name: 'Toggle No'
    })
  )
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'and',
          children: [
            { type: 'condition', field: 'acknowledged', op: 'eq', value: false },
            { type: 'condition', field: 'in_downtime', op: 'eq', value: false }
          ]
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('clearing the state filter restores the full, unfiltered list', async () => {
  mockServices([makeApiEntry()])
  renderApp({ show_indicators: true })

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State' }))
  let panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(
    within(within(panel).getByRole('group', { name: 'Acknowledged' })).getByRole('button', {
      name: 'Toggle Yes'
    })
  )
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  await userEvent.click(screen.getByRole('button', { name: 'Filter State (active)' }))
  panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('activating the unhandled-problems quick filter requests the WARN/CRIT/UNKNOWN, unacked, no-downtime preset', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Unhandled service problems' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'and',
          children: [
            { type: 'condition', field: 'state', op: 'one_of', value: ['WARN', 'CRIT', 'UNKNOWN'] },
            { type: 'condition', field: 'acknowledged', op: 'eq', value: false },
            { type: 'condition', field: 'in_downtime', op: 'eq', value: false }
          ]
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('clicking the unhandled-problems chip again turns it back off', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  const chip = await screen.findByRole('button', { name: 'Unhandled service problems' })
  await userEvent.click(chip)
  await userEvent.click(chip)

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('resetting all filters also turns off the unhandled-problems chip', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Unhandled service problems' }))
  await userEvent.click(screen.getByRole('button', { name: 'Reset search and filters' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('shows a tooltip on the unhandled-problems chip', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  expect(await screen.findByRole('button', { name: 'Unhandled service problems' })).toHaveAttribute(
    'title',
    'Show only services in a problem state (WARN, CRIT or UNKNOWN) that are neither acknowledged nor in a scheduled downtime'
  )
})

test('resetting all filters restores the full, unfiltered list', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Service' }))
  await fireEvent.update(
    within(screen.getByRole('group', { name: 'Filter Service' })).getByRole('textbox'),
    'cpu'
  )
  await userEvent.click(
    within(screen.getByRole('group', { name: 'Filter Service' })).getByRole('button', {
      name: 'Apply'
    })
  )

  await userEvent.click(screen.getByRole('button', { name: 'Filter Summary' }))
  await fireEvent.update(
    within(screen.getByRole('group', { name: 'Filter Summary' })).getByRole('textbox'),
    'timeout'
  )
  await userEvent.click(
    within(screen.getByRole('group', { name: 'Filter Summary' })).getByRole('button', {
      name: 'Apply'
    })
  )

  await userEvent.click(screen.getByRole('button', { name: 'Reset search and filters' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('requests only the states the URL a link arrived on names', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_host_services.py?host=web-1&site=local&filter=${encodeURIComponent(
      JSON.stringify({ type: 'condition', field: 'state', op: 'one_of', value: ['CRIT'] })
    )}`
  )
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByText('Total rows: 1')

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: { type: 'condition', field: 'state', op: 'one_of', value: ['CRIT'] },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('shows a hidden column the filter of a drill-down narrows', async () => {
  const filter = { type: 'condition', field: 'contacts', op: 'one_of', value: ['hh'] }
  window.history.replaceState(
    null,
    '',
    `/monitor_host_services.py?host=web-1&site=local&filter=${encodeURIComponent(
      JSON.stringify(filter)
    )}&_drilled_from=Main`
  )
  mockServices([makeApiEntry()])
  renderApp()

  expect(await screen.findByRole('columnheader', { name: /Contacts/ })).toBeVisible()
})

test('shows the state filter a link arrived with as an active filter', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_host_services.py?host=web-1&site=local&filter=${encodeURIComponent(
      JSON.stringify({ type: 'condition', field: 'state', op: 'one_of', value: ['CRIT'] })
    )}`
  )
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State (active)' }))

  expect(
    within(screen.getByRole('group', { name: 'Filter State' })).getByLabelText('CRIT')
  ).toBeChecked()
})

test('requests services in a picked state that are also flapping', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State' }))
  const panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(within(panel).getByLabelText('CRIT'))
  await userEvent.click(
    within(within(panel).getByRole('group', { name: 'Flapping' })).getByRole('button', {
      name: 'Toggle Yes'
    })
  )
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'and',
          children: [
            { type: 'condition', field: 'state', op: 'one_of', value: ['CRIT'] },
            { type: 'condition', field: 'is_flapping', op: 'eq', value: true }
          ]
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('clearing the state filter also clears its flapping/stale flags', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State' }))
  let panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(
    within(within(panel).getByRole('group', { name: 'Stale' })).getByRole('button', {
      name: 'Toggle Yes'
    })
  )
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  await userEvent.click(screen.getByRole('button', { name: 'Filter State (active)' }))
  panel = screen.getByRole('group', { name: 'Filter State' })
  await userEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
})

test('keeps the host and site params a filter write leaves the URL with', async () => {
  window.history.replaceState(null, '', '/monitor_host_services.py?host=web-1&site=local')
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Service' }))
  const panel = screen.getByRole('group', { name: 'Filter Service' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'cpu')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  const params = new URLSearchParams(window.location.search)
  expect(params.get('host')).toBe('web-1')
  expect(params.get('site')).toBe('local')
  expect(params.get('filter')).toBe(
    JSON.stringify({ type: 'condition', field: 'name', op: 'contains', value: 'cpu' })
  )
})

test('marks the sorted column with its direction', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('button', { name: 'Service' })

  await userEvent.click(screen.getByRole('button', { name: 'Service' }))

  expect(screen.getByRole('columnheader', { name: 'Service' })).toHaveAttribute(
    'aria-sort',
    'ascending'
  )
})

/*
 * Sort and column selection belong in the URL, the way the all hosts listing spells them: a
 * colleague opening the link has to land on the same table, not just the same host.
 */

test('puts a sort the user picked in the URL', async () => {
  window.history.replaceState(null, '', '/monitor_host_services.py?host=web-1&site=local')
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('button', { name: 'Service' })

  await userEvent.click(screen.getByRole('button', { name: 'Service' }))

  const params = new URLSearchParams(window.location.search)
  expect(params.get('sort')).toBe('name:asc')
  expect(params.get('host')).toBe('web-1')
  expect(params.get('site')).toBe('local')
})

test('puts the columns left visible in the URL', async () => {
  window.history.replaceState(null, '', '/monitor_host_services.py?host=web-1&site=local')
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('columnheader', { name: 'Service' })

  await userEvent.click(screen.getByRole('button', { name: 'Show or hide columns' }))
  const picker = screen.getByRole('group', { name: 'Filter columns' })
  await userEvent.click(within(picker).getByRole('button', { name: 'Summary' }))
  await userEvent.click(within(picker).getByRole('button', { name: 'Apply' }))

  expect(new URLSearchParams(window.location.search).get('cols')).toBe(
    'last_state_change,last_check,perfometer'
  )
})

test('leaves a pristine table out of the URL', async () => {
  window.history.replaceState(null, '', '/monitor_host_services.py?host=web-1&site=local')
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('columnheader', { name: 'Service' })

  const params = new URLSearchParams(window.location.search)
  expect(params.get('sort')).toBeNull()
  expect(params.get('cols')).toBeNull()
  // Nothing changed the row limit, so it stays at its default and out of the URL.
  expect(params.get('limit')).toBeNull()
})

test('sorts by the column the URL a link arrived on names', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&sort=state:desc'
  )
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByText('Total rows: 1')

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, sort: ['state:desc'], fields: ['graphs_link', 'custom_icons'] }
    })
  )
  expect(screen.getByRole('columnheader', { name: 'State' })).toHaveAttribute(
    'aria-sort',
    'descending'
  )
})

test('shows the columns the URL a link arrived on names, and asks for their fields', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&cols=summary,labels'
  )
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByText('Total rows: 1')

  expect(screen.getByRole('columnheader', { name: 'Labels' })).toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: 'Check age' })).not.toBeInTheDocument()
  // `state` and `name` cannot be hidden, so the URL never has to name them.
  expect(screen.getByRole('columnheader', { name: 'Service' })).toBeInTheDocument()

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['labels', 'graphs_link', 'custom_icons'] }
    })
  )
})

test('keeps the age names of the timestamp columns when they show a point in time', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&timestamp_format=abs'
  )
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByText('Total rows: 1')

  expect(screen.getByRole('columnheader', { name: 'State age' })).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'Check age' })).toBeInTheDocument()
})

test('falls back to the default ordering when the URL names an unsortable column', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&sort=perfometer:asc'
  )
  // A hand-edited or stale bookmark has to degrade, not error - it says so in the log and the
  // page carries on with what is left.
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByText('Total rows: 1')

  expect(warn).toHaveBeenCalledWith(
    'table state: sort named a column that cannot be sorted (perfometer); dropped it'
  )
  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: { limit: 1000, fields: ['graphs_link', 'custom_icons'] }
    })
  )
  expect(new URLSearchParams(window.location.search).get('sort')).toBeNull()
})

test('a column the URL named is not written to storage until the user changes one', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&cols=summary,labels'
  )
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('columnheader', { name: 'Labels' })

  expect(localStorage.getItem('monitoring-host-services-columns-local-cmkadmin-pro')).toBeNull()
})

test('requests services whose last state change is younger than the entered age', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State age' }))
  const panel = screen.getByRole('group', { name: 'Filter State age' })
  await fireEvent.update(within(panel).getByRole('spinbutton', { name: 'Age' }), '5')
  const before = Math.floor(Date.now() / 1000)
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))
  const after = Math.floor(Date.now() / 1000)

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'condition',
          field: 'last_state_change',
          op: 'gte',
          value: expect.toSatisfy(
            (value: number) => value >= before - 5 * 60 && value <= after - 5 * 60
          )
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('requests services whose last state change is at or after the picked instant', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&timestamp_format=abs'
  )
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State age' }))
  const panel = screen.getByRole('group', { name: 'Filter State age' })
  const from = within(panel).getByRole('group', { name: 'From' })

  await userEvent.click(within(from).getByRole('button', { name: 'Open calendar' }))
  await userEvent.click(within(from).getByRole('button', { name: /\b20,/ }))
  await fireEvent.update(within(from).getByRole('spinbutton', { name: 'Hours' }), '08')
  await fireEvent.update(within(from).getByRole('spinbutton', { name: 'Minutes' }), '45')
  await userEvent.click(within(from).getByRole('button', { name: 'Apply' }))

  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  // The picker works in the browser zone, so the expectation is built from the same local clock.
  const today = new Date()
  const picked = new Date(today.getFullYear(), today.getMonth(), 20, 8, 45).getTime() / 1000

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'condition',
          field: 'last_state_change',
          op: 'gte',
          value: picked
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('a range picked as instants keeps filtering once the ages show as ages', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&timestamp_format=abs'
  )
  mockServices([makeApiEntry()])
  renderApp()

  await userEvent.click(await screen.findByRole('button', { name: 'Filter State age' }))
  const from = within(screen.getByRole('group', { name: 'Filter State age' })).getByRole('group', {
    name: 'From'
  })
  await userEvent.click(within(from).getByRole('button', { name: 'Open calendar' }))
  await userEvent.click(within(from).getByRole('button', { name: /\b1,/ }))
  await fireEvent.update(within(from).getByRole('spinbutton', { name: 'Hours' }), '00')
  await fireEvent.update(within(from).getByRole('spinbutton', { name: 'Minutes' }), '00')
  await userEvent.click(within(from).getByRole('button', { name: 'Apply' }))
  await userEvent.click(
    within(screen.getByRole('group', { name: 'Filter State age' })).getByRole('button', {
      name: 'Apply'
    })
  )

  await userEvent.click(screen.getByRole('button', { name: 'Modify display options' }))
  await userEvent.click(screen.getByRole('combobox', { name: 'Timestamp format' }))
  await userEvent.click(screen.getByRole('option', { name: 'Relative' }))
  await userEvent.click(screen.getByRole('button', { name: 'Submit' }))

  await userEvent.click(screen.getByRole('button', { name: 'Filter State age (active)' }))
  const panel = screen.getByRole('group', { name: 'Filter State age' })
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  const today = new Date()
  const picked = new Date(today.getFullYear(), today.getMonth(), 1, 0, 0).getTime() / 1000

  expect(servicesPost).toHaveBeenLastCalledWith(
    '/monitor/hosts/{hostname}/services',
    expect.objectContaining({
      body: {
        limit: 1000,
        filter: {
          type: 'condition',
          field: 'last_state_change',
          op: 'gte',
          value: expect.toSatisfy((value: number) => Math.abs(value - picked) <= 2)
        },
        fields: ['graphs_link', 'custom_icons']
      }
    })
  )
})

test('a column decision applied in the picker outlives the page', async () => {
  mockServices([makeApiEntry()])
  renderApp()
  await screen.findByRole('columnheader', { name: 'Service' })

  await userEvent.click(screen.getByRole('button', { name: 'Show or hide columns' }))
  await userEvent.click(screen.getByRole('button', { name: 'Labels' }))
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }))

  expect(
    JSON.parse(
      localStorage.getItem('monitoring-host-services-columns-local-cmkadmin-pro') ?? 'null'
    )
  ).toMatchObject({ labels: true })
})

/*
 * The checkboxes are only worth showing where the selection can be acted on, so they follow the
 * permitted actions the page is handed - the same list the action bar follows.
 */

const ACKNOWLEDGE: MonitoringAction = {
  ident: 'acknowledge',
  title: 'Acknowledge problems',
  icon: 'acknowledge'
}

test('offers no row selection to a user permitted no action', async () => {
  mockServices([makeApiEntry()])
  renderApp({ actions: [] })
  await screen.findByRole('columnheader', { name: 'Service' })

  expect(screen.queryByRole('checkbox', { name: 'Select all rows' })).not.toBeInTheDocument()
  expect(
    screen.queryByRole('toolbar', { name: 'Actions for selected services' })
  ).not.toBeInTheDocument()
})

test('offers row selection once one action is permitted', async () => {
  mockServices([makeApiEntry()])
  renderApp({ actions: [ACKNOWLEDGE] })

  expect(await screen.findByRole('checkbox', { name: 'Select all rows' })).toBeInTheDocument()
  expect(screen.getByRole('toolbar', { name: 'Actions for selected services' })).toBeInTheDocument()
})

test('shows the host state and links its name in the page header', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  expect(await screen.findByText('UP')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'web-1' })).toHaveAttribute(
    'href',
    'monitor_all_hosts.py#host=web-1&site=local'
  )
})

test('reads the host of the page alongside its services', async () => {
  mockServices([makeApiEntry()])
  renderApp()

  await screen.findByText('UP')

  expect(postSpy).toHaveBeenCalledWith(
    HOSTS_PATH,
    expect.objectContaining({
      body: expect.objectContaining({
        filter: {
          type: 'and',
          children: [
            { type: 'condition', field: 'name', op: 'matches', value: '^web-1$' },
            { type: 'condition', field: 'site_id', op: 'one_of', value: ['local'] }
          ]
        }
      })
    })
  )
})

describe('a row', () => {
  layOutThePage({ slideIns: true })

  beforeEach(() => {
    vi.spyOn(client, 'GET').mockReturnValue(new Promise(() => {}) as never)
  })

  test('opens the service slide-in when clicked outside its name', async () => {
    mockServices([makeApiEntry()])
    const user = userOnFakeClock()
    renderApp()

    await user.click(await screen.findByText('OK - 15 min load: 0.5'))
    await pastDoubleClick()

    expect(await screen.findByText('Service details')).toBeInTheDocument()
  })
})

describe('the host slide-in', () => {
  layOutThePage({ slideIns: true })

  beforeEach(() => {
    vi.spyOn(client, 'GET').mockReturnValue(new Promise(() => {}) as never)
  })

  test('opens when the host name in the page header is clicked', async () => {
    mockServices([makeApiEntry()])
    renderApp()

    await userEvent.click(await screen.findByRole('link', { name: 'web-1' }))

    expect(await screen.findByText('Host details')).toBeInTheDocument()
  })

  test('offers the host commands the page permits', async () => {
    mockServices([makeApiEntry()])
    renderApp({ host_actions: [ACKNOWLEDGE] })

    await userEvent.click(await screen.findByRole('link', { name: 'web-1' }))

    expect(await screen.findByRole('button', { name: 'Acknowledge problems' })).toBeInTheDocument()
  })

  test('closes the service slide-in it replaces', async () => {
    mockServices([makeApiEntry()])
    renderApp()

    await userEvent.click(await screen.findByRole('button', { name: 'CPU load' }))
    expect(await screen.findByText('Service details')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('link', { name: 'web-1' }))

    expect(await screen.findByText('Host details')).toBeInTheDocument()
    expect(screen.queryByText('Service details')).not.toBeInTheDocument()
  })

  test('closes the host slide-in a service replaces', async () => {
    mockServices([makeApiEntry()])
    renderApp()

    await userEvent.click(await screen.findByRole('link', { name: 'web-1' }))
    expect(await screen.findByText('Host details')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'CPU load' }))

    expect(await screen.findByText('Service details')).toBeInTheDocument()
    expect(screen.queryByText('Host details')).not.toBeInTheDocument()
  })

  describe('with the reload countdown running', () => {
    const POLL_INTERVAL_MS = 1000

    // The clock is faked to drive the countdown, which rules out every testing-library waiter:
    // they advance a faked clock themselves.
    async function renderPolling() {
      vi.useFakeTimers()
      const user = userEvent.setup({ advanceTimers: (ms: number) => vi.advanceTimersByTime(ms) })
      mockServices([makeApiEntry()])
      renderApp({ poll_interval_ms: POLL_INTERVAL_MS })
      await vi.advanceTimersByTimeAsync(0)
      return user
    }

    function serviceReads(): number {
      return servicesPost.mock.calls.length
    }

    async function readsOverSomePolls(): Promise<number> {
      const before = serviceReads()
      await vi.advanceTimersByTimeAsync(3 * POLL_INTERVAL_MS)
      return serviceReads() - before
    }

    afterEach(() => {
      vi.useRealTimers()
    })

    test('holds the table still while the host slide-in is open, and reloads once it closes', async () => {
      const user = await renderPolling()

      await user.click(screen.getByRole('link', { name: 'web-1' }))
      await vi.advanceTimersByTimeAsync(0)
      expect(screen.getByText('Host details')).toBeInTheDocument()
      expect(await readsOverSomePolls()).toBe(0)

      await user.click(screen.getByRole('button', { name: 'Close' }))
      await vi.advanceTimersByTimeAsync(0)

      expect(await readsOverSomePolls()).toBeGreaterThan(0)
    })

    test('keeps the table still across switching between the slide-ins, and reloads once the last closes', async () => {
      const user = await renderPolling()

      await user.click(screen.getByRole('link', { name: 'web-1' }))
      await vi.advanceTimersByTimeAsync(0)
      await user.click(screen.getByRole('button', { name: 'CPU load' }))
      await vi.advanceTimersByTimeAsync(0)
      expect(screen.getByText('Service details')).toBeInTheDocument()
      expect(await readsOverSomePolls()).toBe(0)

      await user.click(screen.getByRole('link', { name: 'web-1' }))
      await vi.advanceTimersByTimeAsync(0)
      expect(screen.getByText('Host details')).toBeInTheDocument()
      expect(await readsOverSomePolls()).toBe(0)

      await user.click(screen.getByRole('button', { name: 'Close' }))
      await vi.advanceTimersByTimeAsync(0)

      expect(await readsOverSomePolls()).toBeGreaterThan(0)
    })
  })

  test('names the host it shows in the URL fragment', async () => {
    mockServices([makeApiEntry()])
    renderApp()

    await userEvent.click(await screen.findByRole('link', { name: 'web-1' }))
    await screen.findByText('Host details')

    const fragment = new URLSearchParams(window.location.hash.slice(1))
    expect(fragment.get('host')).toBe('web-1')
    expect(fragment.get('site')).toBe('local')
  })

  test('names a tab picked in it apart from the tab of the service slide-in', async () => {
    mockServices([makeApiEntry()])
    renderApp()

    await userEvent.click(await screen.findByRole('link', { name: 'web-1' }))
    await userEvent.click(await screen.findByRole('tab', { name: 'History' }))

    const fragment = new URLSearchParams(window.location.hash.slice(1))
    expect(fragment.get('host_tab')).toBe('history')
    expect(fragment.has('tab')).toBe(false)
  })

  test('opens from a link naming the host of the page', async () => {
    window.history.replaceState(
      null,
      '',
      '/monitor_host_services.py?host=web-1&site=local#host=web-1&site=local'
    )
    mockServices([makeApiEntry()])
    renderApp()

    expect(await screen.findByText('Host details')).toBeInTheDocument()
  })
})

test('asks whether the host may be opened in Setup when the page offers host Setup links', async () => {
  mockServices([makeApiEntry()])
  renderApp({
    host_links: [
      {
        ident: 'edit',
        title: 'Edit host',
        icon: 'edit',
        url: 'wato.py?mode=edit_host&host={host}'
      }
    ]
  })

  await screen.findByText('UP')

  expect(postSpy).toHaveBeenCalledWith(
    HOSTS_PATH,
    expect.objectContaining({ body: expect.objectContaining({ fields: ['setup_access'] }) })
  )
})

describe('with the rows laid out', () => {
  layOutThePage({ slideIns: false })

  test('asks for the AI explanation of a row with its host and service state', async () => {
    host = makeApiHost({ state: 'DOWN' })
    mockServices([{ ...makeApiEntry(), state: 'WARN', stale: true }])
    const onExplain = vi.fn()
    document.addEventListener('cmk-ai-explain-button', onExplain)
    renderApp({ ai_explain: true })

    await userEvent.click(await screen.findByRole('button', { name: 'Explain with AI' }))
    document.removeEventListener('cmk-ai-explain-button', onExplain)

    expect(onExplain.mock.calls.map(([event]) => (event as CustomEvent).detail)).toEqual([
      {
        host_name: 'web-1',
        service_name: 'CPU load',
        service_state: 'Warning',
        host_state: 'Down',
        is_stale: true
      }
    ])
  })

  test('offers no AI explanation in the rows while the host is not found', async () => {
    host = makeApiHost({ name: 'db-1' })
    mockServices([makeApiEntry()])
    renderApp({ ai_explain: true })

    await screen.findByRole('button', { name: 'More actions' })

    expect(screen.queryByRole('button', { name: 'Explain with AI' })).not.toBeInTheDocument()
  })

  const COLUMN_UNDER_HEADER = {
    'Select all rows': 'select',
    State: 'state',
    Service: 'name',
    Summary: 'summary',
    Indicator: 'indicator',
    'State age': 'last_state_change',
    'Check age': 'last_check',
    Labels: 'labels',
    Tags: 'tags',
    Contacts: 'contacts',
    'Contact groups': 'contact_groups',
    'Service groups': 'groups',
    'Perf-O-Meter': 'perfometer',
    Actions: 'actions'
  }

  test('puts each cell of a row in the position of its column header', async () => {
    window.history.replaceState(
      null,
      '',
      '/monitor_host_services.py?host=web-1&site=local&cols=summary,indicator,last_state_change,' +
        'last_check,labels,tags,contacts,contact_groups,groups,perfometer'
    )
    mockServices([makeApiEntry()])
    renderApp({ actions: [ACKNOWLEDGE] })
    await screen.findByRole('button', { name: 'CPU load' })

    expect(columnIdsUnderHeaders(Object.keys(COLUMN_UNDER_HEADER))).toEqual(COLUMN_UNDER_HEADER)
  })
})

describe('export', () => {
  let downloads: string[]

  beforeEach(() => {
    downloads = []
    URL.createObjectURL = vi.fn(() => 'blob:services')
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      downloads.push(this.download)
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  async function exportAs(format: 'csv' | 'json'): Promise<void> {
    await screen.findByRole('columnheader', { name: 'Service' })
    await vi.waitUntil(() => servicesPost.mock.calls.length > 0)
    document.dispatchEvent(new CustomEvent(EXPORT_EVENT, { detail: format }))
  }

  test.each(['csv', 'json'] as const)(
    'downloads the services as %s, named after the host',
    async (format) => {
      mockServices([makeApiEntry()])
      renderApp()

      await exportAs(format)
      await vi.waitUntil(() => downloads.length > 0)

      expect(downloads[0]).toMatch(new RegExp(`^web-1-services-.*\\.${format}$`))
    }
  )

  test('says how many services were exported when the row limit left some out', async () => {
    mockServices([makeApiEntry()], { matched: 3, total: 3 })
    renderApp()

    await exportAs('csv')

    expect(
      await screen.findByText('Exported 1 of 3 services. Show more services to export more.')
    ).toBeInTheDocument()
  })

  test('posts the host, the shown columns and the listing to the instant PDF report', async () => {
    const posted: { action: string | null; fields: Record<string, string> }[] = []
    vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(function (
      this: HTMLFormElement
    ) {
      posted.push({
        action: this.getAttribute('action'),
        fields: Object.fromEntries(
          [...new FormData(this).entries()].map(([key, value]) => [key, String(value)])
        )
      })
    })
    window.history.replaceState(
      null,
      '',
      '/monitor_host_services.py?host=web-1&site=local&cols=summary,labels'
    )
    mockServices([makeApiEntry()])
    renderApp()
    await screen.findByRole('columnheader', { name: 'Labels' })
    await vi.waitUntil(() => servicesPost.mock.calls.length > 0)

    document.dispatchEvent(new CustomEvent(EXPORT_EVENT, { detail: 'pdf' }))

    const [report] = posted
    expect([report!.action, report!.fields.host, report!.fields.site]).toEqual([
      'report_instant_host_services.py',
      'web-1',
      'local'
    ])
    expect(report!.fields.cols).toBe('state,name,summary,labels')
    expect(JSON.parse(report!.fields.body!)).toEqual({
      ...servicesPost.mock.lastCall![1].body,
      fields: undefined
    })
  })
})

test('offers the further service commands in the "More" menu', async () => {
  const user = userEvent.setup()
  mockServices([makeApiEntry()])
  renderApp({
    actions: [
      { ident: 'acknowledge', title: 'Acknowledge problems', icon: 'ack' },
      { ident: 'add_comment', title: 'Add comment', icon: 'comment' }
    ]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))

  expect(await screen.findByRole('menuitem', { name: 'Add comment' })).not.toHaveAttribute(
    'data-disabled'
  )
  expect(screen.queryByRole('menuitem', { name: 'Acknowledge problems' })).not.toBeInTheDocument()
})

test('removes the downtime of the selected service after confirming it', async () => {
  const user = userEvent.setup()
  mockServices([
    {
      ...makeApiEntry(),
      modes: [{ id: 'downtime', icon_name: 'downtime', link: '', title: 'In downtime' }]
    }
  ])
  renderApp({
    actions: [
      {
        ident: 'remove_downtimes_hosts_services',
        title: 'Remove downtimes',
        icon: 'downtime'
      }
    ]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Remove downtimes' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('Downtimes: 1')
  postSpy.mockResolvedValueOnce({
    data: { removed: 1 },
    error: undefined,
    response: new Response(null, { status: 200 })
  } as never)
  await user.click(screen.getByRole('button', { name: 'Remove downtimes' }))

  expect(await screen.findByText('Removed downtime of the selected service')).toBeInTheDocument()
  expect(postSpy).toHaveBeenCalledWith(
    '/monitor/services/actions/remove_downtimes',
    expect.objectContaining({
      body: { services: [{ site_id: 'local', host_name: 'web-1', name: 'CPU load' }] }
    })
  )
})

test('archives the events of the host of the selected services after confirming it', async () => {
  const user = userEvent.setup()
  mockServices([makeApiEntry()])
  renderApp({
    actions: [
      { ident: 'ec_archive_events_of_host', title: 'Archive events of hosts', icon: 'archive' }
    ]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Archive events of hosts' }))

  expect(await screen.findByRole('alert')).toHaveTextContent(
    'All events of the host will be removed from the open events list.'
  )
  postSpy.mockResolvedValueOnce({
    data: { archived: 1 },
    error: undefined,
    response: new Response(null, { status: 200 })
  } as never)
  await user.click(screen.getByRole('button', { name: 'Archive events' }))

  expect(await screen.findByText('Events are archived for the selected host')).toBeInTheDocument()
  expect(postSpy).toHaveBeenCalledWith(
    '/monitor/hosts/actions/archive_events',
    expect.objectContaining({ body: { hosts: [{ site_id: 'local', name: 'web-1' }] } })
  )
})

/*
 * Rescheduling from the page, and what its outcome does to the listing. The refresh mechanism
 * itself is covered on the service; what is covered here is which outcome arms it.
 */

const RESCHEDULE: MonitoringAction = {
  ident: 'reschedule',
  title: 'Reschedule active checks',
  icon: 'reload'
}

const SERVICES_LISTING = '/monitor/hosts/{hostname}/services'
const SERVICE_OVERVIEW = '/monitor/hosts/{hostname}/service'
const RESCHEDULE_COMMAND = '/monitor/services/actions/reschedule'

/** When the site rescheduled the checks; a check that last ran since then has run again. */
const RESCHEDULED_AT = 1784023200

/** A service row with the backend's reschedule offer; no target means it cannot be rescheduled. */
function reschedulable(name: string, target?: string): ApiServiceEntry {
  return {
    ...makeApiEntry(),
    name,
    reschedule: {
      label: 'Reschedule check',
      tooltip: 'Reschedule check',
      icon_name: 'reload',
      ...(target === undefined ? {} : { target })
    }
  }
}

/** Whether the check rescheduled has run yet; it runs at once unless a test holds it back. */
let rescheduledCheckRan = true

/** The overview of a service, whose check has run since it was rescheduled or not yet. */
function checkedOverview(name: string): components['schemas']['ServiceOverviewResponse'] {
  return {
    name,
    host_name: 'web-1',
    site_id: 'local',
    state: 'OK',
    is_flapping: false,
    stale: false,
    modes: [],
    host_alias: 'web-1',
    host_state: 'UP',
    host_modes: [],
    legacy_host_status_link: 'view.py?view_name=hoststatus&site=local&host=web-1',
    legacy_service_status_link: 'view.py?view_name=service&site=local&host=web-1',
    legacy_service_parameters_link: 'wato.py?mode=object_parameters&host=web-1',
    legacy_service_discovery_link: null,
    legacy_service_graphs_link: 'view.py?view_name=service_graphs&site=local&host=web-1',
    contact_groups: [],
    summary: 'OK',
    long_output: '',
    last_check: rescheduledCheckRan ? RESCHEDULED_AT + 1 : RESCHEDULED_AT - 60,
    last_state_change: RESCHEDULED_AT - 3600,
    current_attempt: 1,
    max_check_attempts: 3,
    next_check: RESCHEDULED_AT + 60,
    scheduled_by_relay: false,
    tags: {},
    labels: {}
  }
}

/**
 * Answers the endpoints this flow touches; any other POST is a wiring mistake, not a test case.
 * Every read the service panel makes other than of the overview stays open.
 */
function mockBackend(services: ApiServiceEntry[]): void {
  rescheduledCheckRan = true
  vi.spyOn(client, 'GET').mockImplementation(((
    path: string,
    init: { params: { query: { service_name: string } } }
  ) => {
    if (path === SERVICE_OVERVIEW) {
      return Promise.resolve({
        data: checkedOverview(init.params.query.service_name),
        error: undefined,
        response: new Response()
      })
    }
    return new Promise(() => {})
  }) as never)
  postSpy.mockImplementation((path: string, init: { body: { services: unknown[] } }) => {
    if (path === HOSTS_PATH) {
      return Promise.resolve(hostsResponse()) as never
    }
    if (path === SERVICES_LISTING) {
      return Promise.resolve(
        servicesResponse(services, { matched: services.length, total: services.length })
      ) as never
    }
    if (path === RESCHEDULE_COMMAND) {
      return Promise.resolve({
        data: {
          rescheduled: init.body.services.length,
          scheduled_at: RESCHEDULED_AT,
          wait_timeout: 10
        },
        error: undefined,
        response: new Response()
      }) as never
    }
    throw new Error(`unexpected POST to ${path}`)
  })
}

function listingReads(): number {
  return postSpy.mock.calls.filter(([path]: [string]) => path === SERVICES_LISTING).length
}

describe('rescheduling', () => {
  async function rescheduleTheSelection(services: ApiServiceEntry[]): Promise<void> {
    const user = userEvent.setup()
    mockBackend(services)
    renderApp({ actions: [RESCHEDULE] })
    await screen.findByText(`Total rows: ${services.length}`)

    await user.click(screen.getByRole('checkbox', { name: 'Select all rows' }))
    await user.click(screen.getByRole('button', { name: RESCHEDULE.title }))
    // Several rows open the form, which asks over how many minutes to spread the checks.
    await user.click(await screen.findByRole('button', { name: 'Reschedule checks' }))
    await vi.waitFor(rescheduledServices)
  }

  function rescheduledServices(): unknown {
    const call = postSpy.mock.calls.find(([path]: [string]) => path === RESCHEDULE_COMMAND)
    if (call === undefined) {
      throw new Error('no reschedule was sent')
    }
    return (call[1] as { body: { services: unknown } }).body.services
  }

  test('reschedules the Check_MK service once for the services it produces', async () => {
    await rescheduleTheSelection([
      reschedulable('CPU load', 'Check_MK'),
      reschedulable('Memory', 'Check_MK'),
      reschedulable('Check_MK', 'Check_MK')
    ])

    expect(rescheduledServices()).toEqual([
      { site_id: 'local', host_name: 'web-1', name: 'Check_MK' }
    ])
  })

  test('leaves a service that cannot be rescheduled out of the reschedule', async () => {
    await rescheduleTheSelection([reschedulable('HTTP', 'HTTP'), reschedulable('Mount options')])

    expect(rescheduledServices()).toEqual([{ site_id: 'local', host_name: 'web-1', name: 'HTTP' }])
  })

  describe('a moment after it was accepted', () => {
    /*
     * The clock is faked to hold the deferred refresh still, which rules out every
     * testing-library waiter: they advance a faked clock themselves and would fire the very
     * timer under test.
     */
    async function renderWithTheClockHeld(services: ApiServiceEntry[]) {
      vi.useFakeTimers()
      const user = userEvent.setup({ advanceTimers: (ms: number) => vi.advanceTimersByTime(ms) })
      mockBackend(services)
      renderApp({ actions: [RESCHEDULE] })
      await vi.advanceTimersByTimeAsync(0)
      return user
    }

    afterEach(() => {
      vi.useRealTimers()
    })

    // Several checks are spread out, so the reschedule does not wait for them to run.
    test('re-reads the services after a reschedule from the action bar', async () => {
      const user = await renderWithTheClockHeld([
        reschedulable('CPU load', 'CPU load'),
        reschedulable('Memory', 'Memory')
      ])
      await user.click(screen.getByRole('checkbox', { name: 'Select all rows' }))
      await user.click(screen.getByRole('button', { name: RESCHEDULE.title }))
      await vi.advanceTimersByTimeAsync(0)
      await user.click(screen.getByRole('button', { name: 'Reschedule checks' }))
      await vi.advanceTimersByTimeAsync(0)
      expect(screen.getByText('Rescheduled 2 checks')).toBeInTheDocument()
      expect(listingReads()).toBe(1)

      await vi.advanceTimersByTimeAsync(ACTION_REFRESH_DELAY_MS)

      expect(listingReads()).toBe(2)
    })

    describe('from the service panel', () => {
      layOutThePage({ slideIns: true })

      // Rescheduling the one service on show waits for its check to run.
      test('re-reads the services only once the check rescheduled from the service panel ran', async () => {
        const user = await renderWithTheClockHeld([reschedulable('CPU load', 'CPU load')])
        rescheduledCheckRan = false
        await user.click(screen.getByRole('button', { name: 'CPU load' }))
        await vi.advanceTimersByTimeAsync(0)
        await user.click(
          within(screen.getByRole('dialog')).getByRole('button', { name: 'Reschedule check' })
        )
        await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS + ACTION_REFRESH_DELAY_MS)
        expect(listingReads()).toBe(1)

        rescheduledCheckRan = true
        await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS + ACTION_REFRESH_DELAY_MS)

        expect(listingReads()).toBe(2)
      })
    })
  })
})

const UNAPPLIED_FILTERS = [{ id: 'hostgroup', title: 'Host group' }]

test('names the filters of the classic view it was opened from that it does not apply', async () => {
  mockServices([makeApiEntry()])
  renderApp({ unapplied_filters: UNAPPLIED_FILTERS })

  expect(await screen.findByText('Some filters not supported yet: Host group')).toBeVisible()
})

test('drops the unapplied filters from the address bar, keeping the host it shows', async () => {
  window.history.replaceState(
    null,
    '',
    '/monitor_host_services.py?host=web-1&site=local&unapplied=hostgroup'
  )
  mockServices([makeApiEntry()])
  renderApp({ unapplied_filters: UNAPPLIED_FILTERS })

  await screen.findByText('Total rows: 1')

  const params = new URLSearchParams(window.location.search)
  expect([params.has('unapplied'), params.get('host'), params.get('site')]).toEqual([
    false,
    'web-1',
    'local'
  ])
})

test('no longer names the unapplied filters once the user changed the filters', async () => {
  mockServices([makeApiEntry()])
  renderApp({ unapplied_filters: UNAPPLIED_FILTERS })
  await screen.findByText('Some filters not supported yet: Host group')

  await userEvent.click(await screen.findByRole('button', { name: 'Filter Service' }))
  const panel = screen.getByRole('group', { name: 'Filter Service' })
  await fireEvent.update(within(panel).getByRole('textbox'), 'cpu')
  await userEvent.click(within(panel).getByRole('button', { name: 'Apply' }))

  expect(screen.queryByText('Some filters not supported yet: Host group')).toBeNull()
})

test('no longer names the unapplied filters once the user reset them', async () => {
  mockServices([makeApiEntry()])
  renderApp({ unapplied_filters: UNAPPLIED_FILTERS })
  await screen.findByText('Some filters not supported yet: Host group')

  await userEvent.click(screen.getByRole('button', { name: 'Reset search and filters' }))

  expect(screen.queryByText('Some filters not supported yet: Host group')).toBeNull()
})
