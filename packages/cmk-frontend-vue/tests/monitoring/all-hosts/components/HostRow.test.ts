/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Row } from '@tanstack/vue-table'
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen } from '@testing-library/vue'
import { renderDateAndTime } from 'cmk-ui-library/lib/renderTime'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import { afterEach, vi } from 'vitest'
import { defineComponent, h } from 'vue'

import { buildHostColumns } from '@/monitoring/all-hosts/columns'
import HostRow from '@/monitoring/all-hosts/components/HostRow.vue'
import type { HostEntry } from '@/monitoring/shared/api/types'
import { MONITORING_SERVICE } from '@/monitoring/shared/components/MonitoringTableContext'
import type { CellAction } from '@/monitoring/shared/components/cell/ActionsCell.vue'
import type { MonitoringService } from '@/monitoring/shared/services/MonitoringService'
import { columnId } from '@/monitoring/shared/tableState/schema'
import { DEFAULT_DISPLAY_OPTIONS, type DisplayOptions } from '@/monitoring/shared/types'

import { makeListingService } from '../../shared/services/testHelpers'

// 'abs' keeps assertions comparable to plain `renderDateAndTime`, independent of how old
// a fixture's timestamp happens to be relative to the real clock the test runs under.
const DISPLAY_OPTIONS: DisplayOptions = { ...DEFAULT_DISPLAY_OPTIONS, timestampFormat: 'abs' }

function makeHost(overrides: Partial<HostEntry> = {}): HostEntry {
  return {
    name: 'web-1',
    state: 'UP',
    is_flapping: false,
    stale: false,
    address: '10.0.0.1',
    alias: 'web server 1',
    folder: 'Netzwerk / Rechenzentrum 1',
    site_id: 'local',
    num_services: 6,
    num_services_ok: 5,
    num_services_warn: 1,
    num_services_crit: 0,
    num_services_unknown: 0,
    num_services_pending: 0,
    last_check: 1783942710,
    last_state_change: 1783942740,
    legacy_host_status_link: 'view.py?view_name=hoststatus&site=local&host=web-1',
    num_relations: 0,
    ...overrides
  }
}

function makeTableRow(overrides: Partial<Row<HostEntry>> = {}): Row<HostEntry> {
  return {
    getIsSelected: () => false,
    toggleSelected: () => {},
    ...overrides
  } as unknown as Row<HostEntry>
}

interface RowActionProps {
  displayOptions?: DisplayOptions
  readOnly?: boolean
  rowActions?: CellAction[]
  loadActionMenu?: () => Promise<CellAction[]>
}

function mountRow(
  row: HostEntry,
  tableRow: Row<HostEntry> = makeTableRow(),
  actionProps: RowActionProps = {},
  service: MonitoringService<unknown> | null = null
) {
  return render(
    defineComponent({
      components: { HostRow },
      render() {
        return h('table', [
          h('tbody', [
            h('tr', [
              h(HostRow, { row, tableRow, displayOptions: DISPLAY_OPTIONS, ...actionProps })
            ])
          ])
        ])
      }
    }),
    service ? { global: { provide: { [MONITORING_SERVICE as symbol]: service } } } : {}
  )
}

const EDIT_HOST: CellAction = {
  id: 'edit',
  label: 'Edit host' as CellAction['label'],
  icon: 'edit',
  url: 'wato.py?mode=edit_host&host={host}'
}

test('renders host name and ip in their cells', () => {
  mountRow(makeHost({ address: 'fe80::1' }))

  expect(screen.getByTitle('web-1')).toBeInTheDocument()
  expect(screen.getByText('fe80::1')).toBeInTheDocument()
})

test('repeats no ip address on hover that the cell shows in full', async () => {
  mountRow(makeHost({ address: 'fe80::1' }))

  await fireEvent.mouseEnter(screen.getByText('fe80::1'))

  expect(screen.queryByTitle('fe80::1')).not.toBeInTheDocument()
})

const GRAPHS_LINK = 'view.py?view_name=host_graphs&site=local&host=web-1'

afterEach(() => {
  vi.restoreAllMocks()
})

test('links a host with graphs to its graphs page, beside its name', () => {
  const { container } = mountRow(makeHost({ graphs_link: GRAPHS_LINK }))

  const link = screen.getByRole('link', { name: 'Show the graphs of host web-1' })
  expect(link).toHaveAttribute('href', GRAPHS_LINK)
  expect(container.querySelector('td[data-column-id="name"]')).toContainElement(link)
})

test('offers no graphs link for a host without graphs', () => {
  mountRow(makeHost())

  expect(
    screen.queryByRole('link', { name: 'Show the graphs of host web-1' })
  ).not.toBeInTheDocument()
})

test('links to the graphs on a read-only row too, as on a dashboard', () => {
  mountRow(makeHost({ graphs_link: GRAPHS_LINK }), makeTableRow(), { readOnly: true })

  expect(screen.getByRole('link', { name: 'Show the graphs of host web-1' })).toHaveAttribute(
    'href',
    GRAPHS_LINK
  )
})

test('previews the graphs of the host itself, from its own site', async () => {
  const post = vi.spyOn(client, 'POST').mockResolvedValue({
    data: { graphs: [], no_data_message: null },
    response: new Response(null, { status: 200 })
  } as never)
  mountRow(makeHost({ site_id: 'remote', graphs_link: GRAPHS_LINK }))

  await userEvent.hover(screen.getByRole('link', { name: 'Show the graphs of host web-1' }))

  await vi.waitUntil(() => post.mock.calls.length > 0)
  expect(post).toHaveBeenCalledWith(
    '/domain-types/graph/actions/discover_template_graphs/invoke',
    expect.objectContaining({
      body: { hostname: 'web-1', service_description: '_HOST_', site: 'remote', graph_id: null }
    })
  )
})

test('renders alias, folder and formatted timestamps in their cells', () => {
  const host = makeHost()
  mountRow(host)

  expect(screen.getByTitle('web server 1')).toBeInTheDocument()
  expect(screen.getByTitle('Netzwerk / Rechenzentrum 1')).toBeInTheDocument()
  expect(screen.getByTitle(renderDateAndTime(host.last_check!))).toBeInTheDocument()
  expect(screen.getByTitle(renderDateAndTime(host.last_state_change!))).toBeInTheDocument()
})

test('dashes out the timestamps of a host that has never been checked', () => {
  mountRow(makeHost({ last_check: null, last_state_change: null }))

  expect(screen.getAllByText('–')).toHaveLength(2)
})

function ageText(container: Element, columnId: string): Element | null {
  return container.querySelector(`[data-column-id="${columnId}"] .monitoring-string-cell__text`)
}

test('dims the age columns of a host whose ages need no attention', () => {
  const { container } = mountRow(makeHost())

  for (const columnId of ['last_state_change', 'last_check']) {
    expect(ageText(container, columnId)).toHaveClass('monitoring-string-cell__text--secondary')
  }
})

test('flags the check age of a stale host', () => {
  const { container } = mountRow(makeHost({ stale: true }))

  expect(ageText(container, 'last_check')).toHaveClass('monitoring-string-cell__text--error')
})

test('emphasises the state age of a host that changed its state just now', () => {
  const { container } = mountRow(
    makeHost({ last_state_change: Date.now() / 1000 - 60 }),
    makeTableRow(),
    { displayOptions: { ...DISPLAY_OPTIONS, timestampFormat: 'rel' } }
  )

  expect(ageText(container, 'last_state_change')).not.toHaveClass(
    'monitoring-string-cell__text--secondary'
  )
})

test('emits open with the host when the name cell button is clicked', async () => {
  const host = makeHost()
  const onOpen = vi.fn()
  const { container } = render(
    defineComponent({
      components: { HostRow },
      render() {
        return h('table', [
          h('tbody', [
            h('tr', [
              h(HostRow, {
                row: host,
                tableRow: makeTableRow(),
                displayOptions: DISPLAY_OPTIONS,
                onOpen
              })
            ])
          ])
        ])
      }
    })
  )

  const nameButton = container.querySelector('.monitoring-string-cell button')!
  await fireEvent.click(nameButton)

  expect(onOpen).toHaveBeenCalledWith(host)
})

test('renders state badge with success color for state UP', () => {
  const { container } = mountRow(makeHost({ state: 'UP' }))

  const stateTag = container.querySelector('.cmk-state-tag--ok')
  expect(stateTag).not.toBeNull()
  expect(stateTag).toHaveTextContent('UP')
})

test('renders state badge with danger color for state DOWN', () => {
  const { container } = mountRow(makeHost({ state: 'DOWN' }))

  const stateTag = container.querySelector('.cmk-state-tag--critical')
  expect(stateTag).not.toBeNull()
  expect(stateTag).toHaveTextContent('DOWN')
})

test('renders state badge with unknown color for state UNREACHABLE', () => {
  const { container } = mountRow(makeHost({ state: 'UNREACHABLE' }))

  const stateTag = container.querySelector('.cmk-state-tag--unknown')
  expect(stateTag).not.toBeNull()
  expect(stateTag).toHaveTextContent('UNREACH')
})

test('renders the state badge as pending for a host that has never been checked', () => {
  mountRow(makeHost({ state: 'PENDING' }))

  expect(screen.getByText('PENDING')).toBeInTheDocument()
  expect(screen.queryByText('DOWN')).not.toBeInTheDocument()
})

test('renders the flapping icon next to the state badge for a flapping host', () => {
  mountRow(makeHost({ is_flapping: true }))

  expect(screen.getByTitle('Flapping')).toBeInTheDocument()
})

test('renders the stale icon next to the state badge for a stale host', () => {
  mountRow(makeHost({ stale: true }))

  expect(screen.getByTitle('Stale')).toBeInTheDocument()
})

test('renders neither icon for a host that is not flapping nor stale', () => {
  mountRow(makeHost())

  expect(screen.queryByTitle('Flapping')).not.toBeInTheDocument()
  expect(screen.queryByTitle('Stale')).not.toBeInTheDocument()
})

const SERVICE_COUNT_COLUMNS = [
  'num_services',
  'num_services_ok',
  'num_services_warn',
  'num_services_crit',
  'num_services_unknown',
  'num_services_pending'
] as const

function cell(container: Element, columnId: string): HTMLElement {
  const td = container.querySelector<HTMLElement>(`td[data-column-id="${columnId}"]`)
  expect(td, `no cell for column ${columnId}`).not.toBeNull()
  return td!
}

test('renders one cell per service state with its count', () => {
  const { container } = mountRow(
    makeHost({
      num_services: 15,
      num_services_ok: 1,
      num_services_warn: 2,
      num_services_crit: 3,
      num_services_unknown: 4,
      num_services_pending: 5
    })
  )

  const counts = SERVICE_COUNT_COLUMNS.map((id) => cell(container, id).textContent?.trim())
  expect(counts).toEqual(['15', '1', '2', '3', '4', '5'])
})

test('renders its cells in the order the columns are defined in', () => {
  const { container } = mountRow(makeHost(), makeTableRow(), {
    loadActionMenu: () => Promise.resolve([])
  })

  const rendered = Array.from(container.querySelectorAll('td')).map((td) => td.dataset['columnId'])
  const defined = buildHostColumns({
    includeSelect: true,
    showCustomer: true,
    sites: [],
    showRelations: true
  }).map(columnId)

  expect(rendered).toEqual(defined)
})

test('renders the host detail columns before the service count columns', () => {
  const host = makeHost()
  const { container } = mountRow(host)

  const tds = Array.from(container.querySelectorAll('td'))
  const lastCheckIndex = tds.findIndex(
    (td) => td.querySelector(`[title="${renderDateAndTime(host.last_check!)}"]`) !== null
  )
  const numServicesIndex = tds.findIndex((td) => td.textContent?.trim() === '6')

  expect(lastCheckIndex).toBeGreaterThanOrEqual(0)
  expect(numServicesIndex).toBeGreaterThan(lastCheckIndex)
})

function serviceCountLinks(container: Element): Array<HTMLAnchorElement | null> {
  return SERVICE_COUNT_COLUMNS.map((id) => cell(container, id).querySelector('a'))
}

function filterParam(link: HTMLAnchorElement | null | undefined): string | null {
  return new URL(
    link!.getAttribute('href')!,
    'http://checkmk.example/site/check_mk/'
  ).searchParams.get('filter')
}

function stateFilter(...states: string[]): string {
  return JSON.stringify({ type: 'condition', field: 'state', op: 'one_of', value: states })
}

test('links every service count to the services of that host', () => {
  const { container } = mountRow(
    makeHost({
      num_services: 15,
      num_services_ok: 1,
      num_services_warn: 2,
      num_services_crit: 3,
      num_services_unknown: 4,
      num_services_pending: 5
    })
  )

  for (const link of serviceCountLinks(container)) {
    expect(link).toHaveAttribute('target', '_top')
    expect(link!.getAttribute('href')).toContain('monitor_host_services.py?host=web-1&site=local')
  }
})

test('narrows each service count link to the state that column counts', () => {
  const { container } = mountRow(
    makeHost({
      num_services: 15,
      num_services_ok: 1,
      num_services_warn: 2,
      num_services_crit: 3,
      num_services_unknown: 4,
      num_services_pending: 5
    })
  )

  const [total, ok, warn, crit, unknown, pending] = serviceCountLinks(container)
  expect(filterParam(total)).toBeNull()
  expect(filterParam(ok)).toBe(stateFilter('OK'))
  expect(filterParam(warn)).toBe(stateFilter('WARN'))
  expect(filterParam(crit)).toBe(stateFilter('CRIT'))
  expect(filterParam(unknown)).toBe(stateFilter('UNKNOWN'))
  expect(filterParam(pending)).toBe(stateFilter('PENDING'))
})

test('links no service count a host has none of', () => {
  const { container } = mountRow(
    makeHost({
      num_services: 0,
      num_services_ok: 0,
      num_services_warn: 0,
      num_services_crit: 0,
      num_services_unknown: 0,
      num_services_pending: 0
    })
  )

  expect(serviceCountLinks(container)).toEqual([null, null, null, null, null, null])
})

test('toggles the row selection when the checkbox is clicked', async () => {
  const toggleSelected = vi.fn()
  const { container } = mountRow(makeHost(), makeTableRow({ toggleSelected }))

  const checkbox = container.querySelector('.cmk-checkbox__button')!
  await fireEvent.click(checkbox)

  expect(toggleSelected).toHaveBeenCalledWith(true)
})

test('reflects the selected state from the tanstack row', () => {
  const { container } = mountRow(makeHost(), makeTableRow({ getIsSelected: () => true }))

  const checkbox = container.querySelector('.cmk-checkbox__button')!
  expect(checkbox).toHaveAttribute('aria-checked', 'true')
})

test('renders the relation count in the cell following the host name', () => {
  const { container } = mountRow(makeHost({ num_relations: 2 }))

  expect(cell(container, 'num_relations')).toHaveTextContent('2')
  expect(cell(container, 'num_relations').querySelector('button')).not.toBeNull()
})

test('names the relation count button, whose number alone says nothing about it', () => {
  const { container } = mountRow(makeHost({ name: 'web-01', num_relations: 2 }))

  expect(cell(container, 'num_relations').querySelector('button')).toHaveAccessibleName(
    'Show the 2 related hosts of web-01'
  )
})

test('names the button of a host with a single relation in the singular', () => {
  const { container } = mountRow(makeHost({ name: 'web-01', num_relations: 1 }))

  expect(cell(container, 'num_relations').querySelector('button')).toHaveAccessibleName(
    'Show the 1 related host of web-01'
  )
})

test('leaves the relation cell of a host without relations empty and unclickable', () => {
  const { container } = mountRow(makeHost({ num_relations: 0 }))

  expect(cell(container, 'num_relations').textContent?.trim()).toBe('')
  expect(cell(container, 'num_relations').querySelector('button')).toBeNull()
})

test('emits open asking for the relations when the relation count is clicked', async () => {
  const host = makeHost({ num_relations: 2 })
  const onOpen = vi.fn()
  const { container } = render(
    defineComponent({
      components: { HostRow },
      render() {
        return h('table', [
          h('tbody', [
            h('tr', [
              h(HostRow, {
                row: host,
                tableRow: makeTableRow(),
                displayOptions: DISPLAY_OPTIONS,
                onOpen
              })
            ])
          ])
        ])
      }
    })
  )

  await fireEvent.click(cell(container, 'num_relations').querySelector('button')!)

  expect(onOpen).toHaveBeenCalledWith(host, true)
})

test('renders the zero counts as well — one badge per service state column', () => {
  mountRow(
    makeHost({
      num_services_ok: 0,
      num_services_warn: 0,
      num_services_crit: 0,
      num_services_unknown: 0,
      num_services_pending: 0
    })
  )

  expect(screen.getAllByText('0')).toHaveLength(5)
})

test('renders the labels of a host, sorted alphabetically', () => {
  const { container } = mountRow(
    makeHost({
      labels: {
        owner: { value: 'platform', source: 'explicit' },
        'cmk/site': { value: 'heute', source: 'discovered' }
      }
    })
  )

  const tags = Array.from(container.querySelectorAll('[data-label-cell-item]'))
  expect(tags.map((tag) => tag.textContent?.trim())).toEqual(['cmk/site: heute', 'owner: platform'])
})

test('renders the tags of a host, sorted alphabetically', () => {
  const { container } = mountRow(makeHost({ tags: { networking: 'lan', criticality: 'prod' } }))

  const tags = Array.from(container.querySelectorAll('[data-label-cell-item]'))
  expect(tags.map((tag) => tag.textContent?.trim())).toEqual([
    'criticality: prod',
    'networking: lan'
  ])
})

test('renders the contacts of a host, sorted alphabetically', () => {
  const { container } = mountRow(makeHost({ contacts: ['ops', 'hh'] }))

  const tags = Array.from(container.querySelectorAll('[data-label-cell-item]'))
  expect(tags.map((tag) => tag.textContent?.trim())).toEqual(['hh', 'ops'])
})

test('renders the contact groups of a host, sorted alphabetically', () => {
  const { container } = mountRow(makeHost({ contact_groups: ['linux', 'all'] }))

  const tags = Array.from(container.querySelectorAll('[data-label-cell-item]'))
  expect(tags.map((tag) => tag.textContent?.trim())).toEqual(['all', 'linux'])
})

test('renders the host groups of a host, sorted alphabetically', () => {
  const { container } = mountRow(makeHost({ groups: ['web', 'linux'] }))

  const tags = Array.from(container.querySelectorAll('[data-label-cell-item]'))
  expect(tags.map((tag) => tag.textContent?.trim())).toEqual(['linux', 'web'])
})

test('clicking a host group narrows the listing to the hosts in that group', async () => {
  const service = makeListingService()
  mountRow(makeHost({ groups: ['web', 'linux'] }), makeTableRow(), {}, service)

  await fireEvent.click(screen.getByRole('button', { name: 'linux' }))

  expect(service.filterState.value).toStrictEqual({
    type: 'condition',
    field: 'groups',
    op: 'one_of',
    value: ['linux']
  })
})

test('clicking a label narrows the listing to the hosts carrying it', async () => {
  const service = makeListingService()
  mountRow(
    makeHost({ labels: { 'cmk/os_family': { value: 'linux', source: 'discovered' } } }),
    makeTableRow(),
    {},
    service
  )

  await fireEvent.click(screen.getByRole('button', { name: 'cmk/os_family: linux' }))

  expect(service.filterState.value).toStrictEqual({
    type: 'condition',
    field: 'labels',
    op: 'all_of',
    value: ['cmk/os_family:linux']
  })
})

test('clicking a tag narrows the listing to the hosts carrying it', async () => {
  const service = makeListingService()
  mountRow(makeHost({ tags: { criticality: 'prod' } }), makeTableRow(), {}, service)

  await fireEvent.click(screen.getByRole('button', { name: 'criticality: prod' }))

  expect(service.filterState.value).toStrictEqual({
    type: 'condition',
    field: 'tags',
    op: 'all_of',
    value: ['criticality:prod']
  })
})

test.each([
  { name: 'hh', contact: 'hh' },
  { name: 'a name with regex characters', contact: 'foo+bar.baz@example.com' }
])('clicking a contact narrows the listing to exactly that contact: $name', async ({ contact }) => {
  const service = makeListingService()
  mountRow(makeHost({ contacts: [contact, `${contact}admin`] }), makeTableRow(), {}, service)

  await fireEvent.click(screen.getByRole('button', { name: contact }))

  expect(service.filterState.value).toStrictEqual({
    type: 'condition',
    field: 'contacts',
    op: 'one_of',
    value: [contact]
  })
})

test('clicking a contact group narrows the listing to the hosts assigned to it', async () => {
  const service = makeListingService()
  mountRow(makeHost({ contact_groups: ['linux', 'all'] }), makeTableRow(), {}, service)

  await fireEvent.click(screen.getByRole('button', { name: 'linux' }))

  expect(service.filterState.value).toStrictEqual({
    type: 'condition',
    field: 'contact_groups',
    op: 'one_of',
    value: ['linux']
  })
})

test('host groups stay plain where there is no listing to narrow', () => {
  mountRow(makeHost({ groups: ['linux'] }))

  expect(screen.queryByRole('button', { name: 'linux' })).not.toBeInTheDocument()
})

test('renders the customer of a host', () => {
  mountRow(makeHost({ customer: 'Customer A' }))

  expect(screen.getByText('Customer A')).toBeInTheDocument()
})

test('offers the Setup links on a host the user may open in Setup', () => {
  mountRow(makeHost({ setup_access: true }), makeTableRow(), { rowActions: [EDIT_HOST] })

  expect(screen.getByRole('link', { name: 'Edit host' })).toHaveAttribute(
    'href',
    'wato.py?mode=edit_host&host=web-1'
  )
})

test.each<{ overrides: Partial<HostEntry>; case: string }>([
  { overrides: { setup_access: false }, case: 'restricted to other contact groups' },
  { overrides: {}, case: 'not asked about' }
])('offers no Setup link on a host $case', ({ overrides }) => {
  mountRow(makeHost(overrides), makeTableRow(), {
    rowActions: [EDIT_HOST],
    loadActionMenu: () => Promise.resolve([])
  })

  expect(screen.queryByRole('link', { name: 'Edit host' })).not.toBeInTheDocument()
})

const customAction = (ident: string): NonNullable<HostEntry['custom_icons']>[number] => ({
  ident,
  title: `Open ${ident}`,
  icon_name: 'wiki',
  url: `https://${ident}.example.com`,
  target: '_blank'
})

test('shows a custom action left of the Setup links', () => {
  mountRow(makeHost({ setup_access: true, custom_icons: [customAction('wiki')] }), makeTableRow(), {
    rowActions: [EDIT_HOST]
  })

  const custom = screen.getByRole('link', { name: 'Open wiki' })
  expect(custom).toHaveAttribute('href', 'https://wiki.example.com')
  expect(custom).toHaveAttribute('target', '_blank')
  expect(custom.compareDocumentPosition(screen.getByRole('link', { name: 'Edit host' }))).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING
  )
})

test('leaves custom actions beyond two to the action menu', async () => {
  mountRow(
    makeHost({ custom_icons: [customAction('a'), customAction('b'), customAction('c')] }),
    makeTableRow()
  )

  expect(screen.queryByRole('link', { name: 'Open c' })).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'More actions' }))
  expect(await screen.findByRole('menuitem', { name: 'Open c' })).toBeInTheDocument()
})

test("keeps a custom action's link target in the action menu", async () => {
  mountRow(
    makeHost({ custom_icons: [customAction('a'), customAction('b'), customAction('c')] }),
    makeTableRow()
  )

  await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

  expect(await screen.findByRole('menuitem', { name: 'Open c' })).toHaveAttribute(
    'target',
    '_blank'
  )
})

test('shows a custom icon without an action as an indicator, not as an action', () => {
  mountRow(makeHost({ custom_icons: [{ ident: 'plain', title: 'Plain icon', icon_name: 'wiki' }] }))

  expect(screen.queryByRole('link', { name: 'Plain icon' })).not.toBeInTheDocument()
  expect(screen.getByRole('img', { name: 'Plain icon' })).toBeInTheDocument()
})
