/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import {
  FakeResizeObserver,
  deliverSize,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { HttpResponse } from 'msw'
import { afterAll, afterEach, beforeAll, describe, expect, it, onTestFinished, vi } from 'vitest'
import { defineComponent, effectScope, h, nextTick } from 'vue'

import DashboardContentMonitoringTable from '@/dashboard/components/DashboardContent/DashboardContentMonitoringTable.vue'
import { useProvideCmkToken } from '@/dashboard/composables/useCmkToken'
import { useProvideIsPublicDashboard } from '@/dashboard/composables/useIsPublicDashboard'
import type { ComputedMonitoringTable, MonitoringTableContent } from '@/dashboard/types/widget'
import type { HostOverview } from '@/monitoring/shared/api/types'
import { CHECK_POLL_INTERVAL_MS } from '@/monitoring/shared/components/action/actions/reschedule'
import { ACTION_REFRESH_DELAY_MS } from '@/monitoring/shared/constants'
import {
  ACTION_FEEDBACK_STACK,
  useActionFeedbackStack
} from '@/monitoring/shared/services/useActionFeedbackStack'

import { useRequestRecords } from '@tests/dashboard/apiHandlers'
import { makeContentProps } from '@tests/dashboard/contentProps'

const CONTENT: MonitoringTableContent = {
  type: 'monitoring_table',
  table: 'hosts',
  columns: ['state', 'name'],
  sort: ['name:asc'],
  limit: 100,
  date_format: '%Y-%m-%d',
  timestamp_format: 'mixed',
  read_only: false
}

const VALUE: ComputedMonitoringTable = {
  table: 'hosts',
  rows: [
    {
      name: 'heute',
      state: 'UP',
      is_flapping: false,
      stale: false,
      site_id: 'heute',
      legacy_host_status_link: 'view.py?view_name=hoststatus&host=heute&site=heute',
      setup_access: true
    }
  ],
  matched: 1,
  total: 1,
  unapplied_filters: [],
  unreachable_sites: [],
  unsupported_sites: [],
  actions: [{ ident: 'reschedule', title: 'Reschedule', icon: 'reload' }],
  links: [
    { ident: 'edit', title: 'Edit host', icon: 'edit', url: 'wato.py?mode=edit_host&host={host}' }
  ],
  host_actions: [],
  host_links: []
}

const SERVICES_CONTENT: MonitoringTableContent = {
  ...CONTENT,
  table: 'services',
  columns: ['host_name', 'name', 'summary'],
  sort: []
}

const SERVICES_VALUE: ComputedMonitoringTable = {
  ...VALUE,
  table: 'services',
  rows: [
    {
      name: 'Check_MK',
      host_name: 'today',
      site_id: 'today',
      host_state: 'UP',
      state: 'OK',
      is_flapping: false,
      stale: false,
      summary: '[agent] Success',
      last_check: null,
      last_state_change: null,
      reschedule: {
        label: "Reschedule 'Check_MK' service",
        tooltip: "Reschedule 'Check_MK' service",
        icon_name: 'reload-cmk',
        target: 'Check_MK'
      }
    }
  ],
  links: []
}

const SCHEDULED_AT = 1_800_000_000

const HEUTE_OVERVIEW: HostOverview = {
  name: 'heute',
  alias: 'heute',
  address: '127.0.0.1',
  state: 'UP',
  is_flapping: false,
  stale: false,
  site_id: 'heute',
  site_alias: 'heute',
  folder: '',
  customer: null,
  contact_groups: [],
  tags: {},
  labels: {},
  modes: [],
  service_counts: { ok: 0, warn: 0, crit: 0, unknown: 0, pending: 0, total: 0 },
  last_check: SCHEDULED_AT,
  last_state_change: 0,
  legacy_host_status_link: 'view.py?view_name=hoststatus&host=heute&site=heute',
  setup_access: true,
  relations: [],
  more_relations: false
}

const CMK_TOKEN = '0:the-token'

let value: ComputedMonitoringTable = VALUE
const requests = useRequestRecords<components['schemas']['MonitoringTableRequest']>()
const authorizations = useRequestRecords<string | null>()
const reschedules = useRequestRecords<unknown>()
const askedForSetupLinks = useRequestRecords<string | null>()
// When the host's check last ran: by default, since it was rescheduled.
let hostLastCheck = SCHEDULED_AT

const server = useMswServer(
  restApiHttp.post(
    '/domain-types/dashboard/actions/compute-monitoring-table/invoke',
    async ({ request, response }) => {
      requests.push(await request.json())
      authorizations.push(request.headers.get('Authorization'))
      return response(200).json({ domainType: 'widget-compute', value })
    }
  ),
  restApiHttp.get('/monitor/hosts/{hostname}/action_menu', ({ response }) =>
    response(200).json({ items: [] })
  ),
  restApiHttp.get('/monitor/hosts/{hostname}/service/action_menu', ({ request, response }) => {
    askedForSetupLinks.push(new URL(request.url).searchParams.get('include_setup_links'))
    return response(200).json({ items: [] })
  }),
  restApiHttp.post('/monitor/hosts/actions/reschedule', async ({ request, response }) => {
    reschedules.push(await request.json())
    return response(200).json({
      rescheduled: 1,
      scheduled_at: SCHEDULED_AT,
      wait_timeout: 10,
      unreachable_sites: []
    })
  }),
  restApiHttp.get('/monitor/hosts/{hostname}', ({ response }) =>
    response(200).json({ ...HEUTE_OVERVIEW, last_check: hostLastCheck })
  ),
  // A timeout of 0 skips waiting for the service's check, which the hosts' tests cover.
  restApiHttp.post('/monitor/services/actions/reschedule', async ({ request, response }) => {
    reschedules.push(await request.json())
    return response(200).json({
      rescheduled: 1,
      scheduled_at: SCHEDULED_AT,
      wait_timeout: 0,
      unreachable_sites: []
    })
  })
)

const originalOffsetHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')

beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 600 })
})

afterAll(() => {
  if (originalOffsetHeight) {
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', originalOffsetHeight)
  }
})

useFakeResizeObserver(FakeResizeObserver)

afterEach(() => {
  value = VALUE
  hostLastCheck = SCHEDULED_AT
  vi.useRealTimers()
})

/** Renders the widget on a page that tells how the actions run in it go, as a dashboard does. */
async function renderWidget(content: MonitoringTableContent = CONTENT) {
  // The page is gone with the test, which stops the waits for checks still running.
  const page = effectScope()
  onTestFinished(() => page.stop())
  const feedback = page.run(useActionFeedbackStack)!
  const rendered = render(DashboardContentMonitoringTable, {
    props: makeContentProps(content),
    global: { provide: { [ACTION_FEEDBACK_STACK as symbol]: feedback } }
  })
  await nextTick()
  deliverSize(800, 400)
  const told = () => feedback.items.value.map((item) => item.feedback)
  return { ...rendered, told }
}

async function renderInSharedDashboard(content: MonitoringTableContent = CONTENT) {
  const wrapper = defineComponent({
    setup() {
      useProvideCmkToken(CMK_TOKEN)
      useProvideIsPublicDashboard()
      return () => h(DashboardContentMonitoringTable, makeContentProps(content))
    }
  })
  const rendered = render(wrapper)
  await nextTick()
  deliverSize(800, 400)
  return rendered
}

/**
 * Reschedules the host of the hosts table from its row. The clock is faked from the pick on, so
 * that the test advances the wait for the check.
 */
async function rescheduleHeute() {
  const user = userEvent.setup({
    advanceTimers: (ms: number) => {
      if (vi.isFakeTimers()) {
        vi.advanceTimersByTime(ms)
      }
    }
  })
  const rendered = await renderWidget()
  await screen.findByText('heute')
  await user.click(screen.getByRole('button', { name: 'More actions' }))
  const reschedule = await screen.findByRole('menuitem', { name: 'Reschedule' })
  vi.useFakeTimers({ shouldAdvanceTime: true })
  await user.click(reschedule)
  await waitFor(() => expect(reschedules).toHaveLength(1))
  return { ...rendered, user }
}

async function clickHeader(name: string, expectedRequests: number) {
  await userEvent.click(screen.getByRole('button', { name }))
  await waitFor(() => expect(requests).toHaveLength(expectedRequests))
}

describe('DashboardContentMonitoringTable', () => {
  it('shows the hosts the backend selects', async () => {
    await renderWidget()

    expect(await screen.findByText('heute')).toBeInTheDocument()
  })

  it('shows the columns the widget picks, followed by the row actions', async () => {
    await renderWidget()
    await screen.findByText('heute')

    // By name, since a column that fits its header keeps hidden room for the sort position.
    expect(screen.getAllByRole('columnheader')).toEqual(
      ['State', 'Host', 'Actions'].map((name) => screen.getByRole('columnheader', { name }))
    )
  })

  it('asks again in the order a click on a column header picks', async () => {
    await renderWidget()
    await screen.findByText('heute')

    await userEvent.click(screen.getByRole('button', { name: 'Host' }))

    await waitFor(() =>
      expect(requests.at(-1)).toEqual({
        source: { type: 'explicit', content: CONTENT, context: {} },
        sort: ['name:desc']
      })
    )
  })

  it('asks in the newly configured order once the sort changes', async () => {
    const { rerender } = await renderWidget()
    await screen.findByText('heute')
    await userEvent.click(screen.getByRole('button', { name: 'Host' }))
    const content: MonitoringTableContent = { ...CONTENT, sort: ['state:desc'] }

    await rerender(makeContentProps(content))

    await waitFor(() =>
      expect(requests.at(-1)).toEqual({
        source: { type: 'explicit', content, context: {} },
        sort: ['state:desc']
      })
    )
  })

  it("drops the viewer's order once the columns change", async () => {
    const { rerender } = await renderWidget()
    await screen.findByText('heute')
    await userEvent.click(screen.getByRole('button', { name: 'State' }))
    const content: MonitoringTableContent = { ...CONTENT, columns: ['name'] }

    await rerender(makeContentProps(content))

    await waitFor(() =>
      expect(requests.at(-1)).toEqual({
        source: { type: 'explicit', content, context: {} },
        sort: ['name:asc']
      })
    )
  })

  it('fetches again on a refresh tick', async () => {
    const { rerender } = await renderWidget()
    await screen.findByText('heute')

    await rerender(makeContentProps(CONTENT, { tick: 1 }))

    await waitFor(() => expect(requests).toHaveLength(2))
  })

  it('names the sites that cannot be reached', async () => {
    value = { ...VALUE, unreachable_sites: ['remote_1'] }

    await renderWidget()

    expect(
      await screen.findByText('No data could be retrieved from site remote_1.')
    ).toBeInTheDocument()
  })

  it('names the sites that run an unsupported version', async () => {
    value = { ...VALUE, unsupported_sites: ['remote_1'] }

    await renderWidget()

    expect(
      await screen.findByText(
        'Site remote_1 runs an older version than the central site and is not shown here. Update it to the version of the central site, or use the classic views, which still show it.'
      )
    ).toBeInTheDocument()
  })

  it('names the dashboard filters it cannot apply', async () => {
    value = {
      ...VALUE,
      unapplied_filters: [{ id: 'hostgroups', title: 'Host groups' }]
    }

    await renderWidget()

    expect(await screen.findByRole('note')).toHaveTextContent(
      'Some filters not supported yet: Host groups'
    )
  })

  it('goes back to the configured order on the third click on a header', async () => {
    await renderWidget()
    await screen.findByText('heute')

    await clickHeader('State', 2)
    await clickHeader('State', 3)
    await clickHeader('State', 4)

    expect(requests.at(-1)).toEqual({
      source: { type: 'explicit', content: CONTENT, context: {} },
      sort: ['name:asc']
    })
  })

  it('offers the details of a host from its name', async () => {
    await renderWidget()

    expect(await screen.findByRole('button', { name: 'heute' })).toBeInTheDocument()
  })

  it('shows the host name as plain text when the widget is read only', async () => {
    await renderWidget({ ...CONTENT, read_only: true })

    expect(await screen.findByText('heute')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'heute' })).not.toBeInTheDocument()
  })

  it('shows the host name as plain text in the wizard preview', async () => {
    render(DashboardContentMonitoringTable, {
      props: makeContentProps(CONTENT, { isPreview: true })
    })
    await nextTick()
    deliverSize(800, 400)

    expect(await screen.findByText('heute')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'heute' })).not.toBeInTheDocument()
  })

  it('shows the host name as plain text in a shared dashboard', async () => {
    await renderInSharedDashboard()

    expect(await screen.findByText('heute')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'heute' })).not.toBeInTheDocument()
  })

  it('shows every service value under its own header, whatever order the columns have', async () => {
    value = SERVICES_VALUE
    await renderWidget({ ...SERVICES_CONTENT, columns: ['host_name', 'summary', 'name'] })
    await screen.findByText('Check_MK')

    const headers = screen.getAllByRole('columnheader').map((header) => header.textContent?.trim())
    const cells = screen.getAllByRole('cell').map((cell) => cell.textContent?.trim())
    expect(Object.fromEntries(headers.map((header, index) => [header, cells[index]]))).toEqual({
      Service: 'Check_MK',
      Summary: '[agent] Success',
      Host: expect.stringContaining('today'),
      Actions: ''
    })
  })

  it('shows the host of a service as text in a shared dashboard', async () => {
    value = SERVICES_VALUE
    await renderInSharedDashboard(SERVICES_CONTENT)
    await screen.findByText('Check_MK')

    expect(screen.getByRole('cell', { name: /today/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /today/ })).not.toBeInTheDocument()
  })

  it('keeps its links from navigating away in the wizard preview', async () => {
    value = { ...VALUE, rows: [{ ...VALUE.rows[0]!, num_services: 3 }] }
    render(DashboardContentMonitoringTable, {
      props: makeContentProps(
        { ...CONTENT, columns: ['name', 'num_services'] },
        { isPreview: true }
      )
    })
    await nextTick()
    deliverSize(800, 400)

    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    ;(await screen.findByRole('link', { name: '3' })).dispatchEvent(click)

    expect(click.defaultPrevented).toBe(true)
  })

  it('says how many hosts it leaves out beyond its limit', async () => {
    value = { ...VALUE, matched: 250, total: 300 }

    await renderWidget()

    expect(await screen.findByText('Showing 1 of 250 hosts')).toBeInTheDocument()
  })

  it('says nothing about a limit when all hosts fit', async () => {
    await renderWidget()
    await screen.findByText('heute')

    expect(screen.queryByText(/^Showing /)).not.toBeInTheDocument()
  })

  it('shows the empty state when no host matches', async () => {
    value = { ...VALUE, rows: [], matched: 0 }

    await renderWidget()

    expect(await screen.findByText('No results found.')).toBeInTheDocument()
  })

  it('offers a retry when the data cannot be loaded', async () => {
    server.use(
      restApiHttp.post(
        '/domain-types/dashboard/actions/compute-monitoring-table/invoke',
        ({ response }) =>
          response.untyped(HttpResponse.json({ title: 'Internal error' }, { status: 500 }))
      )
    )

    await renderWidget()

    expect(await screen.findByText('Widget data could not be loaded.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('links a host into Setup', async () => {
    await renderWidget()

    expect(await screen.findByRole('link', { name: 'Edit host' })).toHaveAttribute(
      'href',
      'wato.py?mode=edit_host&host=heute'
    )
  })

  it('reschedules the host picked in its row menu', async () => {
    await renderWidget()
    await screen.findByText('heute')

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Reschedule' }))

    await waitFor(() =>
      expect(reschedules).toEqual([
        { hosts: [{ site_id: 'heute', name: 'heute' }], spread_minutes: 5 }
      ])
    )
  })

  it('offers the menu of a row while the check it rescheduled has not run', async () => {
    const { user } = await rescheduleHeute()

    await user.click(screen.getByRole('button', { name: 'More actions' }))

    expect(await screen.findAllByRole('menuitem')).not.toHaveLength(0)
  })

  it('shows the rows anew once the check a row rescheduled has run', async () => {
    await rescheduleHeute()

    await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS + ACTION_REFRESH_DELAY_MS)

    await waitFor(() => expect(requests).toHaveLength(2))
  })

  it('tells that the check a row rescheduled is awaited while it has not run', async () => {
    const { told } = await rescheduleHeute()

    expect(told()).toEqual([
      { variant: 'loading', message: 'Waiting for the check of heute to finish' }
    ])
  })

  it('tells that the check a row rescheduled has run', async () => {
    const { told } = await rescheduleHeute()

    await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS)

    await waitFor(() =>
      expect(told()).toEqual([{ variant: 'success', message: 'The check of heute has run' }])
    )
  })

  it('leaves the rows as they are when the rescheduled check does not run in time', async () => {
    hostLastCheck = SCHEDULED_AT - 60
    const { told } = await rescheduleHeute()

    await vi.advanceTimersByTimeAsync(11 * CHECK_POLL_INTERVAL_MS + ACTION_REFRESH_DELAY_MS)

    await waitFor(() => expect(told()).toMatchObject([{ variant: 'warning' }]))
    expect(requests).toHaveLength(1)
  })

  it('tells that the host picked in its row menu could not be rescheduled', async () => {
    server.use(
      restApiHttp.post('/monitor/hosts/actions/reschedule', ({ response }) =>
        response.untyped(HttpResponse.json({ title: 'Internal error' }, { status: 500 }))
      )
    )
    const { told } = await renderWidget()
    await screen.findByText('heute')

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Reschedule' }))

    await waitFor(() =>
      expect(told()).toEqual([
        {
          variant: 'error',
          heading: 'Could not reschedule the checks for the selected hosts',
          message: 'Retry the command. If it keeps failing, check whether the site is running.'
        }
      ])
    )
  })

  it('reschedules the service a service row names', async () => {
    value = SERVICES_VALUE
    await renderWidget(SERVICES_CONTENT)
    await screen.findByText('Check_MK')

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /Reschedule 'Check_MK'/ }))

    await waitFor(() =>
      expect(reschedules).toEqual([
        {
          services: [{ site_id: 'today', host_name: 'today', name: 'Check_MK' }],
          spread_minutes: 5
        }
      ])
    )
  })

  it('asks the menu of a service row for the links into Setup the table offers', async () => {
    value = {
      ...SERVICES_VALUE,
      links: [
        {
          ident: 'parameters',
          title: 'Parameters',
          icon: 'rulesets',
          url: 'wato.py?mode=object_parameters&host={host}&service={service}'
        }
      ]
    }
    await renderWidget(SERVICES_CONTENT)
    await screen.findByText('Check_MK')

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

    await waitFor(() => expect(askedForSetupLinks).toEqual(['true']))
  })

  it('asks the menu of a service row for no links into Setup the table does not offer', async () => {
    value = SERVICES_VALUE
    await renderWidget(SERVICES_CONTENT)
    await screen.findByText('Check_MK')

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

    await waitFor(() => expect(askedForSetupLinks).toEqual([null]))
  })

  it('offers no row actions in the wizard preview', async () => {
    render(DashboardContentMonitoringTable, {
      props: makeContentProps(CONTENT, { isPreview: true })
    })
    await nextTick()
    deliverSize(800, 400)
    await screen.findByText('heute')

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('offers no row actions outside a dashboard that tells how they go', async () => {
    render(DashboardContentMonitoringTable, { props: makeContentProps(CONTENT) })
    await nextTick()
    deliverSize(800, 400)
    await screen.findByText('heute')

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('offers no row actions when the widget is read only', async () => {
    await renderWidget({ ...CONTENT, read_only: true })
    await screen.findByText('heute')

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('offers no row actions in a shared dashboard', async () => {
    await renderInSharedDashboard()
    await screen.findByText('heute')

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('keeps its links from navigating away in a shared dashboard', async () => {
    value = { ...VALUE, rows: [{ ...VALUE.rows[0]!, num_services: 3 }] }
    await renderInSharedDashboard({ ...CONTENT, columns: ['name', 'num_services'] })

    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    ;(await screen.findByRole('link', { name: '3' })).dispatchEvent(click)

    expect(click.defaultPrevented).toBe(true)
  })

  it('lets its links navigate on a dashboard of the logged-in user', async () => {
    value = { ...VALUE, rows: [{ ...VALUE.rows[0]!, num_services: 3 }] }
    await renderWidget({ ...CONTENT, columns: ['name', 'num_services'] })

    let blocked: boolean | undefined
    const recordAndStopNavigation = (event: Event) => {
      blocked = event.defaultPrevented
      event.preventDefault()
    }
    window.addEventListener('click', recordAndStopNavigation)
    ;(await screen.findByRole('link', { name: '3' })).click()
    window.removeEventListener('click', recordAndStopNavigation)

    expect(blocked).toBe(false)
  })

  it('asks by widget ID with the token of a shared dashboard', async () => {
    await renderInSharedDashboard()
    await screen.findByText('heute')

    expect(requests.at(-1)).toEqual({
      source: { type: 'saved', widget_id: 'test-widget' },
      sort: ['name:asc']
    })
    expect(authorizations.at(-1)).toBe(`CMK-TOKEN ${CMK_TOKEN}`)
  })
})
