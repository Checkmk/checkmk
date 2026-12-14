/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import type {
  MonitoringAction,
  MonitoringAllHostsApp
} from 'cmk-shared-typing/typescript/monitoring/all_hosts'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'

import AllHostsApp from '@/monitoring/all-hosts/AllHostsApp.vue'
import type { HostEntry } from '@/monitoring/shared/api/types'
import { CHECK_POLL_INTERVAL_MS } from '@/monitoring/shared/components/action/actions/reschedule'
import { ACTION_REFRESH_DELAY_MS } from '@/monitoring/shared/constants'

import { pastDoubleClick, userOnFakeClock } from '../shared/deferredClick'
import { layOutThePage } from '../shared/layOutThePage'
import { columnIdsUnderHeaders } from '../shared/rowLayout'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let postSpy: any

beforeEach(() => {
  document.body.innerHTML = '<div class="titlebar"><div class="titlebar-main"></div></div>'
  postSpy = vi.spyOn(client, 'POST')
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  localStorage.clear()
  window.history.replaceState(null, '', '/monitor_all_hosts.py')
})

function makeHost(overrides: Partial<HostEntry> = {}): HostEntry {
  return {
    name: 'web-1',
    state: 'UP',
    is_flapping: false,
    stale: false,
    site_id: 'local',
    address: '10.0.0.1',
    num_services: 1,
    num_services_ok: 1,
    num_services_warn: 0,
    num_services_crit: 0,
    num_services_unknown: 0,
    num_services_pending: 0,
    legacy_host_status_link: 'view.py?view_name=hoststatus&site=local&host=web-1',
    num_relations: 0,
    ...overrides
  }
}

function mockHosts(hosts: HostEntry[], matched: number = hosts.length): void {
  postSpy.mockResolvedValue({
    data: {
      hosts,
      meta: { limit: 1000, matched, total: matched, fields: [] }
    },
    error: undefined,
    response: new Response()
  } as never)
}

const EXPORT_EVENT = 'cmk-monitoring-export'

function renderApp(
  edition: MonitoringAllHostsApp['edition'],
  overrides: Partial<MonitoringAllHostsApp> = {}
) {
  return render(AllHostsApp, {
    props: {
      user_id: 'cmkadmin',
      site: 'local',
      sites: [{ id: 'local', alias: 'Local site' }],
      edition,
      limit_tiers: [1000, 5000],
      unapplied_filters: [],
      dropped_filters: [],
      export_event: EXPORT_EVENT,
      ...overrides
    } satisfies MonitoringAllHostsApp
  })
}

/**
 * The rows themselves are virtualised and never render under jsdom, so these assert what the
 * app asks the API for - which is where an edition-gated column can go wrong.
 */
test.each(['community', 'ultimatemt'] as const)(
  'asks only for the fields of its shown columns and the graphs of its rows on %s',
  async (edition) => {
    mockHosts([makeHost()])
    renderApp(edition)

    await vi.waitUntil(() => postSpy.mock.calls.length > 0)

    expect(postSpy.mock.lastCall![0]).toBe('/monitor/hosts')
    expect(postSpy.mock.lastCall![1].body.fields).toEqual([
      'address',
      'num_services',
      'num_services_ok',
      'num_services_warn',
      'num_services_crit',
      'num_services_unknown',
      'num_services_pending',
      'graphs_link',
      'custom_icons'
    ])
  }
)

test('shows the listing as sorted by host name ascending before the user sorts', async () => {
  mockHosts([makeHost()])
  renderApp('community')

  expect(await screen.findByRole('columnheader', { name: 'Host' })).toHaveAttribute(
    'aria-sort',
    'ascending'
  )
})

test('asks for the hosts sorted by host name ascending before the user sorts', async () => {
  mockHosts([makeHost()])
  renderApp('community')

  await vi.waitUntil(() => postSpy.mock.calls.length > 0)

  expect(postSpy.mock.lastCall![1].body.sort).toEqual(['name:asc'])
})

test('extends the default sort by the State column when it is shift-clicked', async () => {
  const user = userEvent.setup()
  mockHosts([makeHost()])
  renderApp('community')
  const stateHeader = await screen.findByRole('button', { name: 'State' })

  await user.keyboard('{Shift>}')
  await user.click(stateHeader)
  await user.keyboard('{/Shift}')

  expect(postSpy.mock.lastCall![1].body.sort).toEqual(['name:asc', 'state:desc'])
})

const UNHANDLED_PROBLEMS_FILTER = {
  type: 'and',
  children: [
    { type: 'condition', field: 'state', op: 'one_of', value: ['DOWN', 'UNREACHABLE'] },
    { type: 'condition', field: 'acknowledged', op: 'eq', value: false },
    { type: 'condition', field: 'in_downtime', op: 'eq', value: false }
  ]
}

function openWithFilter(filter: object): void {
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(filter))}`
  )
}

test('asks for the hosts a link arrived filtered to with its one and only first request', async () => {
  openWithFilter(UNHANDLED_PROBLEMS_FILTER)
  mockHosts([makeHost()])
  renderApp('community')

  await screen.findByText('Total rows: 1')

  expect(postSpy).toHaveBeenCalledTimes(1)
  expect(postSpy.mock.lastCall![1].body.filter).toEqual(UNHANDLED_PROBLEMS_FILTER)
})

test('shows the unhandled-problems chip as active when a link arrived with its filter', async () => {
  openWithFilter(UNHANDLED_PROBLEMS_FILTER)
  mockHosts([makeHost()])
  renderApp('community')

  expect(await screen.findByRole('button', { name: 'Unhandled host problems' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
})

test('resetting all filters drops the filter a link arrived with', async () => {
  openWithFilter(UNHANDLED_PROBLEMS_FILTER)
  mockHosts([makeHost()])
  renderApp('community')

  await userEvent.click(await screen.findByRole('button', { name: 'Reset search and filters' }))

  expect(postSpy.mock.lastCall![1].body.filter).toBeUndefined()
})

test('never asks for the customer, the API deriving it from the site', async () => {
  mockHosts([makeHost({ customer: 'Customer A' })])
  renderApp('ultimatemt')

  await vi.waitUntil(() => postSpy.mock.calls.length > 0)

  expect(postSpy.mock.lastCall![1].body.fields).not.toContain('customer')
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
  mockHosts([makeHost()])
  renderApp('community', { actions: [] })
  await screen.findByRole('columnheader', { name: 'Host' })

  expect(screen.queryByRole('checkbox', { name: 'Select all rows' })).not.toBeInTheDocument()
  expect(
    screen.queryByRole('toolbar', { name: 'Actions for selected hosts' })
  ).not.toBeInTheDocument()
})

test('offers row selection once one action is permitted', async () => {
  mockHosts([makeHost()])
  renderApp('community', { actions: [ACKNOWLEDGE] })

  expect(await screen.findByRole('checkbox', { name: 'Select all rows' })).toBeInTheDocument()
  expect(screen.getByRole('toolbar', { name: 'Actions for selected hosts' })).toBeInTheDocument()
})

test('offers row selection and the "More" menu for a command found only there', async () => {
  mockHosts([makeHost()])
  renderApp('community', {
    actions: [
      { ident: 'fake_check_result', title: 'Fake check results', icon: 'fake-check-result' }
    ]
  })

  expect(await screen.findByRole('checkbox', { name: 'Select all rows' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument()
})

/*
 * What a command's outcome does to the listing. The refresh mechanism itself is covered on the
 * service; what is covered here is which outcome arms it.
 */

const RESCHEDULE: MonitoringAction = {
  ident: 'reschedule',
  title: 'Reschedule active checks',
  icon: 'reload'
}

const LISTING = '/monitor/hosts'
const RESCHEDULE_COMMAND = '/monitor/hosts/actions/reschedule'
const HOST_OVERVIEW = '/monitor/hosts/{hostname}'
const HOST_ACTION_MENU = '/monitor/hosts/{hostname}/action_menu'
const SCHEDULED_AT = 1_800_000_000

/** Answers the endpoints this flow touches; any other is a wiring mistake, not a test case. */
function mockBackend(commandFails: boolean): void {
  postSpy.mockImplementation((path: string) => {
    if (path === LISTING) {
      return Promise.resolve({
        data: {
          hosts: [makeHost()],
          meta: { limit: 1000, matched: 1, total: 1, fields: [] }
        },
        error: undefined,
        response: new Response()
      })
    }
    if (path === RESCHEDULE_COMMAND) {
      return commandFails
        ? Promise.resolve({
            data: undefined,
            error: {},
            response: new Response('', { status: 403, statusText: 'Forbidden' })
          })
        : Promise.resolve({
            data: { rescheduled: 1, scheduled_at: SCHEDULED_AT, wait_timeout: 10 },
            error: undefined,
            response: new Response()
          })
    }
    throw new Error(`unexpected POST to ${path}`)
  })
  // Rescheduling the one host waits for its check, which the overview says has run since.
  vi.spyOn(client, 'GET').mockImplementation(((path: string) => {
    if (path === HOST_OVERVIEW) {
      return Promise.resolve({
        data: { last_check: SCHEDULED_AT },
        error: undefined,
        response: new Response()
      })
    }
    if (path === HOST_ACTION_MENU) {
      return Promise.resolve({ data: { items: [] }, error: undefined, response: new Response() })
    }
    throw new Error(`unexpected GET to ${path}`)
  }) as never)
}

function listingReads(): number {
  return postSpy.mock.calls.filter(([path]: [string]) => path === LISTING).length
}

/*
 * Loads one host, selects it and runs the reschedule command on it. Reschedule is the one command
 * that runs on click, so this reaches an outcome without a form.
 *
 * The clock is faked to hold the deferred refresh still, which rules out every testing-library
 * waiter: they advance a faked clock themselves and would fire the very timer under test.
 */
async function rescheduleTheOnlyHost(commandFails: boolean): Promise<void> {
  vi.useFakeTimers()
  const user = userEvent.setup({ advanceTimers: (ms: number) => vi.advanceTimersByTime(ms) })
  mockBackend(commandFails)

  renderApp('community', { actions: [RESCHEDULE] })
  await vi.advanceTimersByTimeAsync(0)

  await user.click(screen.getByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: RESCHEDULE.title }))
  await vi.advanceTimersByTimeAsync(0)
}

test('re-reads the listing a moment after a command the site accepted', async () => {
  await rescheduleTheOnlyHost(false)
  await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS)

  expect(screen.getByText('The check of web-1 has run')).toBeInTheDocument()
  expect(listingReads()).toBe(1)

  await vi.advanceTimersByTimeAsync(ACTION_REFRESH_DELAY_MS)

  expect(listingReads()).toBe(2)
})

test('leaves the listing alone after a command the site refused', async () => {
  await rescheduleTheOnlyHost(true)

  expect(
    screen.getByText('Could not reschedule the checks for the selected hosts')
  ).toBeInTheDocument()

  await vi.advanceTimersByTimeAsync(ACTION_REFRESH_DELAY_MS)

  expect(listingReads()).toBe(1)
})

describe('with the rows laid out, without slide-ins', () => {
  layOutThePage({ slideIns: false })

  test('re-reads the listing once the check a row rescheduled has run', async () => {
    mockBackend(false)
    renderApp('community', { actions: [RESCHEDULE] })
    const user = userEvent.setup({
      advanceTimers: (ms: number) => {
        if (vi.isFakeTimers()) {
          vi.advanceTimersByTime(ms)
        }
      }
    })
    await user.click(await screen.findByRole('button', { name: 'More actions' }))
    const reschedule = await screen.findByRole('menuitem', { name: RESCHEDULE.title })
    vi.useFakeTimers({ shouldAdvanceTime: true })

    await user.click(reschedule)
    await vi.advanceTimersByTimeAsync(CHECK_POLL_INTERVAL_MS + ACTION_REFRESH_DELAY_MS)

    await waitFor(() => expect(listingReads()).toBe(2))
  })

  test('typing letters focuses the first host name containing them', async () => {
    mockHosts([makeHost({ name: 'dbnode' }), makeHost({ name: 'cpunode' })])
    renderApp('community')
    const target = await screen.findByRole('button', { name: 'cpunode' })

    await userEvent.keyboard('cpu')

    expect(target).toHaveFocus()
    expect(screen.getByRole('status')).toHaveTextContent('cpu')
  })

  const COLUMN_UNDER_HEADER = {
    'Select all rows': 'select',
    State: 'state',
    Host: 'name',
    Relations: 'num_relations',
    'Host alias': 'alias',
    'IP address': 'address',
    Indicator: 'indicator',
    Folder: 'folder',
    Site: 'site_id',
    'Check age': 'last_check',
    'State age': 'last_state_change',
    Labels: 'labels',
    Tags: 'tags',
    Contacts: 'contacts',
    'Contact groups': 'contact_groups',
    'Host groups': 'groups',
    'All services': 'num_services',
    OK: 'num_services_ok',
    Wa: 'num_services_warn',
    Cr: 'num_services_crit',
    Un: 'num_services_unknown',
    Pd: 'num_services_pending',
    Customer: 'customer',
    Actions: 'actions'
  }

  test('puts each cell of a row in the position of its column header', async () => {
    window.history.replaceState(
      null,
      '',
      '/monitor_all_hosts.py?cols=num_relations,alias,address,indicator,folder,site_id,last_check,' +
        'last_state_change,labels,tags,contacts,contact_groups,groups,num_services,' +
        'num_services_ok,num_services_warn,num_services_crit,num_services_unknown,' +
        'num_services_pending,customer'
    )
    mockHosts([makeHost()])
    renderApp('ultimatemt', { show_relations: true, actions: [ACKNOWLEDGE] })
    await screen.findByRole('button', { name: 'web-1' })

    expect(columnIdsUnderHeaders(Object.keys(COLUMN_UNDER_HEADER))).toEqual(COLUMN_UNDER_HEADER)
  })

  test('labels the Indicator column header with text, not an icon', async () => {
    window.history.replaceState(null, '', '/monitor_all_hosts.py?cols=indicator')
    mockHosts([makeHost()])
    renderApp('community')
    await screen.findByRole('button', { name: 'web-1' })

    expect(screen.getByRole('columnheader', { name: 'Indicator' })).toHaveTextContent(/^Indicator$/)
  })
})

/*
 * The Export CSV entry lives in the legacy page menu, which reaches the app through a document
 * event. jsdom has no object URLs and does not download, so the test records the file name the
 * download link was clicked with.
 */

let downloads: string[]

function stubDownloads(): void {
  downloads = []
  URL.createObjectURL = vi.fn(() => 'blob:hosts')
  URL.revokeObjectURL = vi.fn()
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement
  ) {
    downloads.push(this.download)
  })
}

async function exportCsv(): Promise<void> {
  await screen.findByRole('columnheader', { name: 'Host' })
  await vi.waitUntil(() => postSpy.mock.calls.length > 0)
  document.dispatchEvent(new CustomEvent(EXPORT_EVENT, { detail: 'csv' }))
}

test('says how many hosts were exported when the row limit left some out', async () => {
  const user = userEvent.setup()
  stubDownloads()
  mockHosts([makeHost(), makeHost({ name: 'web-2' })], 3)
  renderApp('community')

  await exportCsv()

  expect(
    await screen.findByText('Exported 2 of 3 hosts. Show more hosts to export more.')
  ).toBeInTheDocument()
  expect(downloads).toEqual([expect.stringMatching(/^all_hosts-.*\.csv$/)])

  await user.click(screen.getByRole('button', { name: 'Dismiss' }))

  expect(screen.queryByText(/^Exported/)).not.toBeInTheDocument()
})

test('suggests narrowing the filters when no higher row limit is left', async () => {
  stubDownloads()
  mockHosts([makeHost(), makeHost({ name: 'web-2' })], 3)
  renderApp('community', { limit_tiers: [1000] })

  await exportCsv()

  expect(
    await screen.findByText('Exported 2 of 3 hosts. Narrow the filters to export all of them.')
  ).toBeInTheDocument()
})

test('exports without a note when every matching host is loaded', async () => {
  stubDownloads()
  mockHosts([makeHost(), makeHost({ name: 'web-2' })])
  renderApp('community')

  await exportCsv()
  await vi.waitUntil(() => downloads.length > 0)

  expect(screen.queryByText(/^Exported/)).not.toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('exports nothing and says so when the hosts could not be loaded', async () => {
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
  stubDownloads()
  postSpy.mockResolvedValue({
    data: undefined,
    error: {},
    response: new Response('', { status: 500, statusText: 'Internal Server Error' })
  } as never)
  renderApp('community')

  await exportCsv()

  expect(
    await screen.findByText('The hosts could not be loaded, so nothing was exported.')
  ).toBeInTheDocument()
  expect(downloads).toEqual([])
  expect(consoleError).toHaveBeenCalled()
})

test('posts the shown columns and the listing to the instant PDF report', async () => {
  const posted: Record<string, string>[] = []
  vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(function (
    this: HTMLFormElement
  ) {
    expect(this.getAttribute('action')).toBe('report_instant_all_hosts.py')
    posted.push(
      Object.fromEntries(
        [...new FormData(this).entries()].map(([key, value]) => [key, String(value)])
      )
    )
  })
  window.history.replaceState(null, '', '/monitor_all_hosts.py?cols=address')
  mockHosts([makeHost()])
  renderApp('pro')
  await screen.findByRole('columnheader', { name: 'Host' })
  await vi.waitUntil(() => postSpy.mock.calls.length > 0)

  document.dispatchEvent(new CustomEvent(EXPORT_EVENT, { detail: 'pdf' }))

  expect(posted[0]!.cols).toBe('state,name,address')
  expect(JSON.parse(posted[0]!.body!)).toMatchObject({ sort: ['name:asc'] })
})

test('adds a comment to the selected host on its own site from the "More" menu', async () => {
  const user = userEvent.setup()
  mockHosts([makeHost({ site_id: 'remote' })])
  renderApp('community', {
    actions: [{ ident: 'add_comment', title: 'Add comment', icon: 'comment' }]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Add comment' }))
  // The closing menu hands the focus back to its button first.
  await waitFor(() => expect(screen.getByRole('button', { name: 'More' })).toHaveFocus())
  // jsdom gives every element an empty box, which the split pane's resize handle takes as a hit,
  // swallowing the click that would focus the field.
  screen.getByPlaceholderText('Enter a comment…').focus()
  await user.keyboard('Disk swap planned')
  postSpy.mockResolvedValueOnce({
    data: { commented: 1 },
    error: undefined,
    response: new Response(null, { status: 200 })
  } as never)
  await user.click(screen.getByRole('button', { name: 'Add comment' }))

  expect(await screen.findByText('Added comment to the selected host')).toBeInTheDocument()
  expect(postSpy).toHaveBeenCalledWith(
    '/monitor/hosts/actions/add_comment',
    expect.objectContaining({
      body: { hosts: [{ site_id: 'remote', name: 'web-1' }], comment: 'Disk swap planned' }
    })
  )
})

test('disables the notifications of the selected host from the "More" menu', async () => {
  const user = userEvent.setup()
  mockHosts([makeHost()])
  renderApp('community', {
    actions: [
      { ident: 'notifications', title: 'Enable/disable notifications', icon: 'notifications' }
    ]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Enable/disable notifications' }))
  await user.click(await screen.findByRole('radio', { name: 'Disable' }))
  postSpy.mockResolvedValueOnce({
    data: { modified: 1 },
    error: undefined,
    response: new Response(null, { status: 200 })
  } as never)
  await user.click(screen.getByRole('button', { name: 'Confirm' }))

  expect(
    await screen.findByText('Disabled notifications for the selected host')
  ).toBeInTheDocument()
  expect(postSpy).toHaveBeenCalledWith(
    '/monitor/hosts/actions/toggle_attribute',
    expect.objectContaining({
      body: {
        hosts: [{ site_id: 'local', name: 'web-1' }],
        attribute: 'notifications',
        enabled: false
      }
    })
  )
})

const ACKNOWLEDGED = {
  id: 'acknowledged' as const,
  icon_name: 'ack',
  link: '',
  title: 'Acknowledged'
}

test('removes the acknowledgement of the selected host after confirming it', async () => {
  const user = userEvent.setup()
  mockHosts([makeHost({ modes: [ACKNOWLEDGED] }), makeHost({ name: 'web-2' })])
  renderApp('community', {
    actions: [{ ident: 'remove_acknowledgments', title: 'Remove acknowledgements', icon: 'ack' }]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Remove acknowledgements' }))

  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Selected hosts: 2 | Total hosts: 2')
  expect(alert).toHaveTextContent('Acknowledgements: 1')
  postSpy.mockResolvedValueOnce({
    data: { removed: 1 },
    error: undefined,
    response: new Response(null, { status: 200 })
  } as never)
  await user.click(screen.getByRole('button', { name: 'Remove acknowledgements' }))

  expect(
    await screen.findByText('Removed acknowledgement of the selected host')
  ).toBeInTheDocument()
  expect(postSpy).toHaveBeenCalledWith(
    '/monitor/hosts/actions/remove_acknowledgements',
    expect.objectContaining({ body: { hosts: [{ site_id: 'local', name: 'web-1' }] } })
  )
})

test('cancelling the confirmation removes nothing', async () => {
  const user = userEvent.setup()
  mockHosts([makeHost({ modes: [ACKNOWLEDGED] })])
  renderApp('community', {
    actions: [{ ident: 'remove_acknowledgments', title: 'Remove acknowledgements', icon: 'ack' }]
  })

  await user.click(await screen.findByRole('checkbox', { name: 'Select all rows' }))
  await user.click(screen.getByRole('button', { name: 'More' }))
  await user.click(await screen.findByRole('menuitem', { name: 'Remove acknowledgements' }))
  await user.click(await screen.findByRole('button', { name: 'Cancel' }))

  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(postSpy).not.toHaveBeenCalledWith(
    '/monitor/hosts/actions/remove_acknowledgements',
    expect.anything()
  )
})

describe('with the rows laid out', () => {
  layOutThePage({ slideIns: true })

  beforeEach(() => {
    vi.spyOn(client, 'GET').mockReturnValue(new Promise(() => {}) as never)
  })

  test('opens the slide-in of a row clicked outside its name', async () => {
    mockHosts([makeHost({ address: '10.0.0.7' })])
    const user = userOnFakeClock()
    renderApp('community')

    await user.click(await screen.findByText('10.0.0.7'))
    await pastDoubleClick()

    expect(await screen.findByText('Host details')).toBeInTheDocument()
  })

  test('only closes the open row limit selector on a click in a row', async () => {
    mockHosts([makeHost({ address: '10.0.0.7' })])
    const user = userOnFakeClock()
    renderApp('community')
    const limitSelector = await screen.findByLabelText('Show:')

    await user.click(limitSelector)
    expect(limitSelector).toHaveAttribute('aria-expanded', 'true')
    await user.click(await screen.findByText('10.0.0.7'))
    await pastDoubleClick()

    expect(limitSelector).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Host details')).not.toBeInTheDocument()
  })
})

const UNAPPLIED_FILTERS = [
  { id: 'wato_folder', title: 'Folder' },
  { id: 'hostgroup', title: 'Host group' }
]

test('names the filters of the classic view it was opened from that it does not apply', async () => {
  mockHosts([makeHost()])
  renderApp('community', { unapplied_filters: UNAPPLIED_FILTERS })

  expect(
    await screen.findByText('Some filters not supported yet: Folder, Host group')
  ).toBeVisible()
})

test('names the unapplied filters next to the filter it applies from the classic view', async () => {
  const filter = { type: 'condition', field: 'name', op: 'contains', value: 'web' }
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(filter))}&unapplied=wato_folder`
  )
  mockHosts([makeHost()])
  renderApp('community', { unapplied_filters: [UNAPPLIED_FILTERS[0]!] })

  await screen.findByText('Total rows: 1')

  expect(screen.getByText('Some filters not supported yet: Folder')).toBeVisible()
})

test('names the filters the dashboard link left out before those it does not apply', async () => {
  mockHosts([makeHost()])
  renderApp('community', {
    unapplied_filters: [UNAPPLIED_FILTERS[0]!],
    dropped_filters: [{ id: 'siteopt', title: 'Site' }]
  })

  expect(
    await screen.findByText(
      'Some filters could not be carried over from the clicked object: Site. ' +
        'Some filters not supported yet: Folder'
    )
  ).toBeVisible()
})

test('drops the filters the dashboard link left out from the address bar', async () => {
  window.history.replaceState(null, '', '/monitor_all_hosts.py?dropped=siteopt')
  mockHosts([makeHost()])
  renderApp('community', { dropped_filters: [{ id: 'siteopt', title: 'Site' }] })

  await screen.findByText('Total rows: 1')

  expect(new URLSearchParams(window.location.search).has('dropped')).toBe(false)
})

const ALIAS_FILTER = { type: 'condition', field: 'alias', op: 'contains', value: 'web' }

test('points out a filter on a hidden column', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(ALIAS_FILTER))}`
  )
  mockHosts([makeHost()])
  renderApp('community')

  expect(await screen.findByText('Filters active in hidden columns')).toBeVisible()
})

test('does not point out a filter on a shown column', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?cols=alias&filter=${encodeURIComponent(JSON.stringify(ALIAS_FILTER))}`
  )
  mockHosts([makeHost()])
  renderApp('community')

  await screen.findByText('Total rows: 1')

  expect(screen.queryByText('Filters active in hidden columns')).toBeNull()
})

test('shows a hidden column the filter of a drill-down narrows', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(ALIAS_FILTER))}&_drilled_from=Main`
  )
  mockHosts([makeHost()])
  renderApp('community')

  expect(await screen.findByRole('columnheader', { name: /Host alias/ })).toBeVisible()
})

test('names the unapplied filters along with a filter on a hidden column', async () => {
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(ALIAS_FILTER))}&unapplied=wato_folder`
  )
  mockHosts([makeHost()])
  renderApp('community', { unapplied_filters: [UNAPPLIED_FILTERS[0]!] })

  expect(
    await screen.findByText(
      'Some filters not supported yet: Folder; others active in hidden columns'
    )
  ).toBeVisible()
})

test('drops the unapplied filters from the address bar, keeping the filter it applies', async () => {
  const filter = { type: 'condition', field: 'name', op: 'contains', value: 'web' }
  window.history.replaceState(
    null,
    '',
    `/monitor_all_hosts.py?filter=${encodeURIComponent(JSON.stringify(filter))}&unapplied=wato_folder`
  )
  mockHosts([makeHost()])
  renderApp('community', { unapplied_filters: [UNAPPLIED_FILTERS[0]!] })

  await screen.findByText('Total rows: 1')

  const params = new URLSearchParams(window.location.search)
  expect([params.has('unapplied'), JSON.parse(params.get('filter')!)]).toEqual([false, filter])
})
