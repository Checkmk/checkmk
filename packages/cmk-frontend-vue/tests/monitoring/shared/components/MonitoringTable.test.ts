/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type {
  ColumnDef,
  ColumnFiltersState,
  ColumnPinningState,
  SortingState,
  Row as TableRow,
  VisibilityState
} from '@tanstack/vue-table'
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, within } from '@testing-library/vue'
import {
  FakeResizeObserver,
  deliverSize,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { type Ref, defineComponent, h, inject, nextTick, provide, ref } from 'vue'

import MonitoringTable from '@/monitoring/shared/components/MonitoringTable.vue'
import {
  COLUMN_LAYOUT_KEY,
  MONITORING_SERVICE,
  TABLE_BORDER_SPACING,
  WRAPS_TEXT
} from '@/monitoring/shared/components/MonitoringTableContext'
import { fitColumnsToContent } from '@/monitoring/shared/components/contentColumns'
import type { FetchState, MonitoringService } from '@/monitoring/shared/services/MonitoringService'
import type { TextWrapping } from '@/monitoring/shared/types'

const originalOffsetHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
const originalOffsetWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')

beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 600 })
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, value: 800 })
})

afterAll(() => {
  if (originalOffsetHeight) {
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', originalOffsetHeight)
  }
  if (originalOffsetWidth) {
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', originalOffsetWidth)
  }
})

interface Row {
  id: string
  name: string
  state: number
}

const COLUMNS: ColumnDef<Row>[] = [
  {
    id: 'name',
    accessorKey: 'name',
    header: 'Name',
    enableSorting: true,
    meta: { filter: { type: 'checkbox-list', field: 'name', options: [] } }
  },
  {
    id: 'state',
    accessorKey: 'state',
    header: 'State',
    enableSorting: true,
    meta: { filter: { type: 'checkbox-list', field: 'state', options: [] } }
  },
  { id: 'actions', header: 'Actions', enableSorting: false }
]

/** The same table as {@link COLUMNS}, plus the column that turns row selection on. */
const COLUMNS_WITH_SELECT: ColumnDef<Row>[] = [
  { id: 'select', header: '', enableSorting: false, meta: { selectColumn: true } },
  ...COLUMNS
]

function makeRows(count: number): Row[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `row-${i}`,
    name: `host-${i}`,
    state: i % 3
  }))
}

function makeMockService(
  sortState: SortingState = [],
  onSortUpdate: (value: SortingState) => void = () => {},
  columnVisibility: Ref<VisibilityState> = ref({})
) {
  return {
    sortState: ref<SortingState>(sortState),
    updateSort: vi.fn((newSort: SortingState) => {
      onSortUpdate(newSort)
    }),
    columnVisibility,
    rowToReveal: ref<Row | null>(null),
    beginAutoPause: vi.fn(),
    endAutoPause: vi.fn()
  }
}

const layoutProbe = defineComponent({
  setup() {
    const columns = inject(COLUMN_LAYOUT_KEY, null)
    return () =>
      h(
        'td',
        {
          'data-testid': 'layout-probe',
          'data-widths': JSON.stringify(
            Object.fromEntries(
              [...(columns?.value.entries() ?? [])].map(([id, info]) => [id, info.width])
            )
          ),
          'data-pinned': JSON.stringify(
            [...(columns?.value.entries() ?? [])]
              .filter(([, info]) => info.pinnedLeft !== null || info.pinnedRight !== null)
              .map(([id]) => id)
          )
        },
        [...(columns?.value.keys() ?? [])].join(',')
      )
  }
})

function probedLayout(): string {
  return screen.getAllByTestId('layout-probe')[0]!.textContent ?? ''
}

function probedWidth(columnId: string): number | null {
  const widths = JSON.parse(
    screen.getAllByTestId('layout-probe')[0]!.dataset.widths ?? '{}'
  ) as Record<string, number | null>
  return widths[columnId] ?? null
}

function probedPinnedColumns(): string[] {
  return JSON.parse(screen.getAllByTestId('layout-probe')[0]!.dataset.pinned ?? '[]') as string[]
}

type RowSlot = (props: {
  row: Row
  index: number
  tableRow: TableRow<Row>
}) => ReturnType<typeof h> | ReturnType<typeof h>[]

function defaultRow({ row, index, tableRow }: Parameters<RowSlot>[0]): ReturnType<typeof h>[] {
  return [
    h('td', { 'data-testid': `row-${row.id}` }, `${index}:${row.name}`),
    h('td', { 'data-testid': `can-select-${row.id}` }, String(tableRow.getCanSelect())),
    h(layoutProbe)
  ]
}

function mountTable(overrides: {
  rows?: Row[]
  columns?: ColumnDef<Row>[]
  fetchState?: FetchState
  hasLoaded?: boolean
  loadFailed?: boolean
  onRetry?: () => void
  sortState?: SortingState
  filterState?: ColumnFiltersState
  columnVisibility?: Ref<VisibilityState>
  onSortUpdate?: (value: SortingState) => void
  onFilterUpdate?: (value: ColumnFiltersState) => void
  getRowKey?: (row: Row, index: number) => string | number
  columnPinning?: ColumnPinningState
  textWrapping?: TextWrapping
  row?: RowSlot
}) {
  const rows = overrides.rows ?? makeRows(3)
  const columns = overrides.columns ?? COLUMNS
  const fetchState = overrides.fetchState ?? 'idle'
  const hasLoaded = overrides.hasLoaded ?? true
  const loadFailed = overrides.loadFailed ?? false
  const onRetry = overrides.onRetry ?? (() => {})
  const filterState = overrides.filterState ?? []
  const onFilterUpdate = overrides.onFilterUpdate ?? (() => {})
  const getRowKey = overrides.getRowKey
  const columnPinning = overrides.columnPinning
  const textWrapping = overrides.textWrapping
  const rowSlot = overrides.row ?? defaultRow
  const mockService = makeMockService(
    overrides.sortState,
    overrides.onSortUpdate,
    overrides.columnVisibility
  )

  return {
    mockService,
    ...render(
      defineComponent({
        components: { MonitoringTable },
        setup() {
          provide(MONITORING_SERVICE, mockService as unknown as MonitoringService<unknown>)
          return {
            rows,
            columns,
            fetchState,
            hasLoaded,
            loadFailed,
            onRetry,
            filterState,
            onFilterUpdate,
            getRowKey,
            columnPinning,
            textWrapping
          }
        },
        render() {
          return h(
            MonitoringTable<Row>,
            {
              rows: this.rows,
              fetchState: this.fetchState,
              hasLoaded: this.hasLoaded,
              loadFailed: this.loadFailed,
              columns: this.columns,
              filterState: this.filterState,
              ...(this.getRowKey ? { getRowKey: this.getRowKey } : {}),
              ...(this.columnPinning ? { columnPinning: this.columnPinning } : {}),
              ...(this.textWrapping ? { textWrapping: this.textWrapping } : {}),
              'onUpdate:filterState': this.onFilterUpdate,
              onRetry: this.onRetry
            },
            {
              row: rowSlot,
              'empty-state': () => h('div', { 'data-testid': 'empty-state' }, 'nothing here')
            }
          )
        }
      })
    )
  }
}

test('renders all columns in the header', () => {
  mountTable({})

  expect(screen.getByRole('columnheader', { name: 'Name' })).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'State' })).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'Actions' })).toBeInTheDocument()
})

async function flushVirtualizer(): Promise<void> {
  await nextTick()
  await nextTick()
}

test('renders one row per item via the row slot', async () => {
  mountTable({ rows: makeRows(3) })
  await flushVirtualizer()

  expect(screen.getByTestId('row-row-0')).toHaveTextContent('0:host-0')
  expect(screen.getByTestId('row-row-1')).toHaveTextContent('1:host-1')
  expect(screen.getByTestId('row-row-2')).toHaveTextContent('2:host-2')
})

const wrapProbe = defineComponent({
  setup() {
    const wrapsText = inject(WRAPS_TEXT, null)
    return () => h('td', { 'data-testid': 'wrap-probe' }, String(wrapsText?.value))
  }
})

test.each([
  [undefined, 'false'],
  ['clip' as const, 'false'],
  ['wrap' as const, 'true']
])('tells its cells whether text wraps for %s', async (textWrapping, wraps) => {
  mountTable({ ...(textWrapping ? { textWrapping } : {}), row: () => [h(wrapProbe)] })
  await flushVirtualizer()

  expect(screen.getAllByTestId('wrap-probe')[0]).toHaveTextContent(wraps)
})

test('sortable headers render as buttons; non-sortable headers do not', () => {
  mountTable({})

  expect(screen.getByRole('button', { name: 'Name' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'State' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Actions' })).not.toBeInTheDocument()
})

test('clicking a sortable header calls updateSort with the new sort', async () => {
  const onSortUpdate = vi.fn()
  mountTable({ onSortUpdate })

  await fireEvent.click(screen.getByRole('button', { name: 'Name' }))

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  const next = onSortUpdate.mock.calls[0]![0] as SortingState
  expect(next).toEqual([{ id: 'name', desc: false }])
})

test('clicking the header of a secondary sort key makes it the only sort, ascending', async () => {
  const onSortUpdate = vi.fn()
  mountTable({
    sortState: [
      { id: 'state', desc: false },
      { id: 'name', desc: false }
    ],
    onSortUpdate
  })

  await fireEvent.click(screen.getByRole('button', { name: 'Name' }))

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'name', desc: false }])
})

test('clicking the header of the primary sort key flips its direction', async () => {
  const onSortUpdate = vi.fn()
  mountTable({
    sortState: [
      { id: 'name', desc: false },
      { id: 'state', desc: false }
    ],
    onSortUpdate
  })

  await fireEvent.click(screen.getByRole('button', { name: 'Name' }))

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'name', desc: true }])
})

test('aria-sort reflects the active sort direction', () => {
  mountTable({ sortState: [{ id: 'state', desc: true }] })

  expect(screen.getByRole('columnheader', { name: 'State' })).toHaveAttribute(
    'aria-sort',
    'descending'
  )
  expect(screen.getByRole('columnheader', { name: 'Name' })).toHaveAttribute('aria-sort', 'none')
})

async function pickSortDirection(column: string, direction: string): Promise<void> {
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: `Filter ${column}` }))
  await user.click(screen.getByRole('button', { name: direction }))
}

test('the column panel sorts the column ascending', async () => {
  const onSortUpdate = vi.fn()
  mountTable({ onSortUpdate })

  await pickSortDirection('Name', 'Sort ascending')

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'name', desc: false }])
})

test('the column panel sorts the column descending', async () => {
  const onSortUpdate = vi.fn()
  mountTable({ onSortUpdate })

  await pickSortDirection('Name', 'Sort descending')

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'name', desc: true }])
})

test('the column panel drops only its own column out of a multi-column sort', async () => {
  const onSortUpdate = vi.fn()
  mountTable({
    sortState: [
      { id: 'name', desc: true },
      { id: 'state', desc: false }
    ],
    onSortUpdate
  })

  await pickSortDirection('Name', 'No sorting / default sorting')

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'state', desc: false }])
})

test('the column panel marks the direction the column is sorted by', async () => {
  const user = userEvent.setup()
  mountTable({ sortState: [{ id: 'name', desc: true }] })

  await user.click(screen.getByRole('button', { name: 'Filter Name' }))

  expect(screen.getByRole('button', { name: 'Sort descending' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  expect(screen.getByRole('button', { name: 'Sort ascending' })).toHaveAttribute(
    'aria-pressed',
    'false'
  )
})

async function pickInPanelSection(column: string, section: string, direction: string) {
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: `Filter ${column}` }))
  const group = screen.getByRole('group', { name: section })
  await user.click(within(group).getByRole('button', { name: direction }))
}

test('the column panel extends the active sort by its column', async () => {
  const onSortUpdate = vi.fn()
  mountTable({ sortState: [{ id: 'name', desc: false }], onSortUpdate })

  await pickInPanelSection('State', 'Extend active sorting of "Name" by', 'Sort descending')

  expect(onSortUpdate).toHaveBeenCalledTimes(1)
  expect(onSortUpdate.mock.calls[0]![0]).toEqual([
    { id: 'name', desc: false },
    { id: 'state', desc: true }
  ])
})

test('the column panel offers no extension while nothing else is sorted', async () => {
  const user = userEvent.setup()
  mountTable({ sortState: [{ id: 'name', desc: false }] })

  await user.click(screen.getByRole('button', { name: 'Filter Name' }))

  expect(screen.queryByRole('group', { name: /Extend active sorting/ })).not.toBeInTheDocument()
})

test('the column panel marks the direction a column extends the sort by', async () => {
  const user = userEvent.setup()
  mountTable({
    sortState: [
      { id: 'name', desc: false },
      { id: 'state', desc: true }
    ]
  })

  await user.click(screen.getByRole('button', { name: 'Filter State' }))

  const extend = screen.getByRole('group', { name: 'Extend active sorting of "Name" by' })
  expect(within(extend).getByRole('button', { name: 'Sort descending' })).toHaveAttribute(
    'aria-pressed',
    'true'
  )
  const own = screen.getByRole('group', { name: 'Sort by this column' })
  expect(within(own).getByRole('button', { name: 'No sorting / default sorting' })).toHaveAttribute(
    'aria-pressed',
    'false'
  )
})

test('sorting by a column that extends the sort makes it the only sort', async () => {
  const onSortUpdate = vi.fn()
  mountTable({
    sortState: [
      { id: 'name', desc: false },
      { id: 'state', desc: true }
    ],
    onSortUpdate
  })

  await pickInPanelSection('State', 'Sort by this column', 'Sort ascending')

  expect(onSortUpdate.mock.calls[0]![0]).toEqual([{ id: 'state', desc: false }])
})

test('turning the primary sort column around keeps the columns extending it', async () => {
  const onSortUpdate = vi.fn()
  mountTable({
    sortState: [
      { id: 'name', desc: true },
      { id: 'state', desc: false }
    ],
    onSortUpdate
  })

  await pickInPanelSection('Name', 'Sort by this column', 'Sort ascending')

  expect(onSortUpdate.mock.calls[0]![0]).toEqual([
    { id: 'name', desc: false },
    { id: 'state', desc: false }
  ])
})

test('the header of an open column panel stacks above the other headers', async () => {
  const user = userEvent.setup()
  mountTable({})

  await user.click(screen.getByRole('button', { name: 'Filter State' }))

  expect(screen.getByRole('columnheader', { name: /State/ }).style.zIndex).toBe('4')
  expect(screen.getByRole('columnheader', { name: /Name/ }).style.zIndex).toBe('')

  await user.click(screen.getByRole('button', { name: 'Cancel' }))

  expect(screen.getByRole('columnheader', { name: /State/ }).style.zIndex).toBe('')
})

test('headers number the sort order once more than one column sorts', () => {
  mountTable({
    sortState: [
      { id: 'state', desc: true },
      { id: 'name', desc: false }
    ]
  })

  expect(screen.getByRole('button', { name: 'State' })).toHaveTextContent(/^State\s*1$/)
  expect(screen.getByRole('button', { name: 'Name' })).toHaveTextContent(/^Name\s*2$/)
})

test('headers do not number a single-column sort', () => {
  mountTable({ sortState: [{ id: 'name', desc: false }] })

  expect(screen.getByRole('button', { name: 'Name' })).toHaveTextContent(/^Name$/)
})

test('aria-busy is true while a fetch is in flight', () => {
  const { container } = mountTable({ fetchState: 'background' })

  expect(container.querySelector('.monitoring-table')).toHaveAttribute('aria-busy', 'true')
})

test('aria-busy is false when idle', () => {
  const { container } = mountTable({ fetchState: 'idle' })

  expect(container.querySelector('.monitoring-table')).toHaveAttribute('aria-busy', 'false')
})

test('shows the skeleton on the initial load (foreground fetch before first settle)', () => {
  const { container } = mountTable({ rows: [], fetchState: 'foreground', hasLoaded: false })

  // The real table carries the monitoring-table__table class; the skeleton does not.
  expect(container.querySelector('.monitoring-table__table')).not.toBeInTheDocument()
})

test('keeps the table mounted during a background refresh after the first load', async () => {
  const { container } = mountTable({ rows: makeRows(3), fetchState: 'background', hasLoaded: true })
  await flushVirtualizer()

  // No skeleton swap: the existing table stays so the poll does not visibly rebuild it.
  expect(container.querySelector('.monitoring-table__table')).toBeInTheDocument()
  expect(screen.getByTestId('row-row-0')).toHaveTextContent('0:host-0')
})

test('keeps the empty state during a background refresh of an empty result', () => {
  // A result set that is genuinely empty must not flash back to the skeleton on
  // every poll — once loaded, the empty state stays put while the poll runs.
  const { container } = mountTable({ rows: [], fetchState: 'background', hasLoaded: true })

  expect(container.querySelector('.monitoring-table__table')).toBeInTheDocument()
  expect(screen.getByTestId('empty-state')).toBeInTheDocument()
})

test('shows the skeleton during a foreground reload (search/filter/sort) after the first load', () => {
  const { container } = mountTable({
    rows: makeRows(3),
    fetchState: 'foreground',
    hasLoaded: true
  })

  // A foreground reload swaps back to the skeleton, just like the initial load.
  expect(container.querySelector('.monitoring-table__table')).not.toBeInTheDocument()
})

test('does not flash the empty state during a foreground reload of a previously empty result', () => {
  const { container } = mountTable({
    rows: [],
    fetchState: 'foreground',
    hasLoaded: true
  })

  expect(container.querySelector('.monitoring-table__table')).not.toBeInTheDocument()
  expect(screen.queryByTestId('empty-state')).not.toBeInTheDocument()
})

test('uses getRowKey for row keying when provided', async () => {
  mountTable({
    rows: makeRows(2),
    getRowKey: (row) => row.id
  })
  await flushVirtualizer()

  expect(screen.getByTestId('row-row-0')).toBeInTheDocument()
  expect(screen.getByTestId('row-row-1')).toBeInTheDocument()
})

test('says the results could not be loaded when the fetch failed', () => {
  mountTable({ rows: [], hasLoaded: true, loadFailed: true })

  expect(screen.getByRole('alert')).toHaveTextContent('Could not load the results')
})

test('does not pass a failed fetch off as an empty result', () => {
  mountTable({ rows: [], hasLoaded: true, loadFailed: true })

  expect(screen.queryByTestId('empty-state')).not.toBeInTheDocument()
})

test('offers a retry for a failed fetch', async () => {
  const onRetry = vi.fn()
  mountTable({ rows: [], hasLoaded: true, loadFailed: true, onRetry })

  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))

  expect(onRetry).toHaveBeenCalledOnce()
})

test('renders the empty-state slot when there are no rows and not loading', () => {
  mountTable({ rows: [] })

  expect(screen.getByTestId('empty-state')).toBeInTheDocument()
})

test('does not render the empty-state slot during the initial load', () => {
  mountTable({ rows: [], fetchState: 'foreground', hasLoaded: false })

  expect(screen.queryByTestId('empty-state')).not.toBeInTheDocument()
})

test('does not render the empty-state slot when there are rows', () => {
  mountTable({ rows: makeRows(3) })

  expect(screen.queryByTestId('empty-state')).not.toBeInTheDocument()
})

test('disables the sort buttons in the empty state', () => {
  mountTable({ rows: [] })

  expect(screen.getByRole('button', { name: 'Name' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'State' })).toBeDisabled()
})

test('keeps the sort buttons enabled when there are rows', () => {
  mountTable({ rows: makeRows(3) })

  expect(screen.getByRole('button', { name: 'Name' })).toBeEnabled()
})

test('keeps the filter buttons enabled in the empty state', () => {
  mountTable({ rows: [] })

  expect(screen.getByRole('button', { name: 'Filter Name' })).toBeEnabled()
  expect(screen.getByRole('button', { name: 'Filter State' })).toBeEnabled()
})

test('keeps the filter buttons enabled when there are rows', () => {
  mountTable({ rows: makeRows(3) })

  expect(screen.getByRole('button', { name: 'Filter Name' })).toBeEnabled()
})

test('hides a column the service marks invisible', () => {
  mountTable({ columnVisibility: ref({ state: false }) })

  expect(screen.getByRole('columnheader', { name: 'Name' })).toBeInTheDocument()
  expect(screen.queryByRole('columnheader', { name: 'State' })).not.toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'Actions' })).toBeInTheDocument()
})

test('keeps a hidden column out of the provided column layout', async () => {
  mountTable({ columnVisibility: ref({ state: false }) })
  await flushVirtualizer()

  expect(probedLayout()).toBe('name,actions')
})

test('picks up a visibility change without a remount', async () => {
  const columnVisibility = ref<VisibilityState>({})
  mountTable({ columnVisibility })
  await flushVirtualizer()
  expect(probedLayout()).toBe('name,state,actions')

  columnVisibility.value = { name: false }
  await flushVirtualizer()

  expect(screen.queryByRole('columnheader', { name: 'Name' })).not.toBeInTheDocument()
  expect(probedLayout()).toBe('state,actions')
})

test('clicking a disabled header in the empty state does not sort', async () => {
  const onSortUpdate = vi.fn()
  mountTable({ rows: [], onSortUpdate })

  // userEvent honours the disabled attribute (a real click is suppressed),
  // unlike fireEvent which dispatches the event regardless.
  await userEvent.click(screen.getByRole('button', { name: 'Name' }))

  expect(onSortUpdate).not.toHaveBeenCalled()
})

test('consumes a reveal request for a row it lists', async () => {
  const rows = makeRows(3)
  const { mockService } = mountTable({ rows })
  await flushVirtualizer()

  mockService.rowToReveal.value = rows[2]!
  await flushVirtualizer()

  expect(mockService.rowToReveal.value).toBeNull()
})

test('consumes a reveal request for a row it does not list, rather than holding it', async () => {
  const { mockService } = mountTable({ rows: makeRows(3) })
  await flushVirtualizer()

  mockService.rowToReveal.value = { id: 'elsewhere', name: 'host-9', state: 0 }
  await flushVirtualizer()

  expect(mockService.rowToReveal.value).toBeNull()
})

/*
 * The select column is the switch for row selection: a table without it belongs to a user who may
 * run no command, and must not offer a selection at all - not even to a programmatic caller.
 */

test('offers no row selection while no column declares itself the select column', async () => {
  mountTable({})
  await flushVirtualizer()

  expect(screen.queryByRole('checkbox', { name: 'Select all rows' })).not.toBeInTheDocument()
  expect(screen.getByTestId('can-select-row-0')).toHaveTextContent('false')
})

test('offers row selection once a column declares itself the select column', async () => {
  mountTable({ columns: COLUMNS_WITH_SELECT })
  await flushVirtualizer()

  expect(screen.getByRole('checkbox', { name: 'Select all rows' })).toBeInTheDocument()
  expect(screen.getByTestId('can-select-row-0')).toHaveTextContent('true')
})

test('the select-all hit area carries a native tooltip, since the checkbox itself cannot', async () => {
  const { container } = mountTable({ columns: COLUMNS_WITH_SELECT })
  await flushVirtualizer()

  // The checkbox has `pointer-events: none` here (see .monitoring-table-header__select
  // :deep(.cmk-checkbox__container)), so a title on it would never be hovered.
  expect(container.querySelector('.monitoring-table-header__select')).toHaveAttribute(
    'title',
    'Select all rows'
  )
})

test('a header label that fits shows no tooltip repeating it', async () => {
  const user = userEvent.setup()
  mountTable({})

  const header = screen.getByRole('button', { name: 'Name' })
  await user.hover(header)

  expect(header).not.toHaveAttribute('title')
})

test('a truncated header label shows its full text as a tooltip', async () => {
  const user = userEvent.setup()
  mountTable({})

  const header = screen.getByRole('button', { name: 'Name' })
  const label = header.querySelector('.monitoring-table-header__label')!
  Object.defineProperty(label, 'scrollWidth', { configurable: true, value: 120 })
  Object.defineProperty(label, 'clientWidth', { configurable: true, value: 40 })
  await user.hover(header)

  expect(header).toHaveAttribute('title', 'Name')
})

describe('a column that fits its header', () => {
  const FIT_COLUMNS: ColumnDef<Row>[] = [
    { id: 'mode', header: 'Mode', enableSorting: false, minSize: 56, meta: { fitHeader: true } },
    { id: 'actions', header: 'Actions', enableSorting: false, minSize: 56 }
  ]

  // jsdom does no layout: every header cell is 60px wide, of which a sort button gets 40px and
  // its label 20px, while the label's text needs `textWidth`. The sort icon is 10px wide, the sort
  // position 6px.
  let textWidth: number

  useFakeResizeObserver(FakeResizeObserver)

  function resizeHeader(): void {
    const thead = document.querySelector('thead')!
    FakeResizeObserver.instances.find((observer) => observer.observed.has(thead))!.fire()
  }

  beforeEach(() => {
    textWidth = 50
    const elementRect = HTMLElement.prototype.getBoundingClientRect
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      if (this.tagName === 'TH') {
        return { width: 60 } as DOMRect
      }
      if (this.classList.contains('monitoring-table-header__header-button')) {
        return { width: 40 } as DOMRect
      }
      if (this.classList.contains('monitoring-table-header__label')) {
        return { width: 20 } as DOMRect
      }
      if (this.classList.contains('monitoring-table-header__sort-icon')) {
        return { width: 10 } as DOMRect
      }
      if (this.classList.contains('monitoring-table-header__sort-position')) {
        return { width: 6 } as DOMRect
      }
      return elementRect.call(this)
    })
    vi.spyOn(document, 'createRange').mockReturnValue({
      selectNodeContents: () => {},
      getBoundingClientRect: () => ({ width: textWidth }) as DOMRect
    } as unknown as Range)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  test('grows past its minimum width when its label would be cut', async () => {
    mountTable({ columns: FIT_COLUMNS })
    await nextTick()

    expect(probedWidth('mode')).toBe(90)
  })

  test('grows by its maximum growth beyond the width its header needs', async () => {
    mountTable({
      columns: [{ ...FIT_COLUMNS[0]!, meta: { fitHeader: true, maxGrowth: 10 } }, FIT_COLUMNS[1]!]
    })
    await nextTick()
    deliverSize(1000, 600)
    await nextTick()

    expect(probedWidth('mode')).toBe(100)
  })

  test('leaves the columns that do not fit their header at their minimum width', async () => {
    mountTable({ columns: FIT_COLUMNS })
    await nextTick()

    expect(probedWidth('actions')).toBe(56)
  })

  test('measures its header again once the header resizes', async () => {
    mountTable({ columns: FIT_COLUMNS })
    await nextTick()

    textWidth = 70
    resizeHeader()
    await nextTick()

    expect(probedWidth('mode')).toBe(110)
  })

  test('still fits its header when it is shown again after being hidden', async () => {
    const columnVisibility = ref<VisibilityState>({})
    mountTable({ columns: FIT_COLUMNS, columnVisibility })
    await nextTick()

    columnVisibility.value = { mode: false }
    await nextTick()
    resizeHeader()
    columnVisibility.value = {}
    await nextTick()

    expect(probedWidth('mode')).toBe(90)
  })

  test.each<{ sorting: string; sortState: SortingState }>([
    { sorting: 'not sorted by', sortState: [] },
    { sorting: 'sorted by', sortState: [{ id: 'mode', desc: false }] },
    {
      sorting: 'sorted by after another column',
      sortState: [
        { id: 'actions', desc: false },
        { id: 'mode', desc: true }
      ]
    }
  ])('keeps room for its sort icon and position while $sorting', async ({ sortState }) => {
    mountTable({
      columns: [{ ...FIT_COLUMNS[0]!, accessorKey: 'name', enableSorting: true }, FIT_COLUMNS[1]!],
      sortState
    })
    await nextTick()

    expect(probedWidth('mode')).toBe(60 - 40 + 50 + 10 + 6)
  })
})

describe('the width left beyond the minimums', () => {
  // A table with n columns spends n + 1 px on border spacing.
  async function mountSizedTable(columns: ColumnDef<Row>[], width: number): Promise<void> {
    mountTable({ columns })
    await nextTick()
    deliverSize(width + columns.length + 1, 600)
    await nextTick()
  }

  useFakeResizeObserver(FakeResizeObserver)

  test('goes to the columns in proportion to how much they grow', async () => {
    await mountSizedTable(
      [
        { id: 'name', header: 'Name', minSize: 100 },
        { id: 'state', header: 'State', minSize: 100, meta: { grow: 3 } }
      ],
      500
    )

    expect([probedWidth('name'), probedWidth('state')]).toEqual([175, 325])
  })

  test('that a column cannot take for its maximum goes to the others', async () => {
    await mountSizedTable(
      [
        { id: 'name', header: 'Name', minSize: 100, maxSize: 150, meta: { grow: 3 } },
        { id: 'state', header: 'State', minSize: 100 },
        { id: 'actions', header: 'Actions', minSize: 100 }
      ],
      600
    )

    expect([probedWidth('name'), probedWidth('state'), probedWidth('actions')]).toEqual([
      150, 225, 225
    ])
  })

  test('a column grows at most by its maximum growth beyond its minimum', async () => {
    await mountSizedTable(
      [
        { id: 'name', header: 'Name', minSize: 100, maxSize: 110, meta: { maxGrowth: 30 } },
        { id: 'state', header: 'State', minSize: 100 }
      ],
      500
    )

    expect([probedWidth('name'), probedWidth('state')]).toEqual([130, 370])
  })

  test('goes to the other columns once a column fitted to its content fits', async () => {
    await mountSizedTable(
      fitColumnsToContent<Row>(
        [
          { accessorKey: 'name', header: 'Name', minSize: 100, maxSize: 300 },
          { id: 'state', header: 'State', minSize: 100 }
        ],
        { name: 250 }
      ),
      600
    )

    expect([probedWidth('name'), probedWidth('state')]).toEqual([250, 350])
  })
})

describe('pinned columns', () => {
  // Together the columns need 1200px, more than any of the widths below offer.
  const WIDE_COLUMNS: ColumnDef<Row>[] = COLUMNS.map((column) => ({ ...column, minSize: 400 }))
  const PINNING: ColumnPinningState = { left: ['name'], right: ['actions'] }

  async function mountPinnedTable(width: number): Promise<void> {
    mountTable({ columns: WIDE_COLUMNS, columnPinning: PINNING })
    await nextTick()
    deliverSize(width, 600)
    await nextTick()
  }

  useFakeResizeObserver(FakeResizeObserver)

  test('stay in place while the table scrolls', async () => {
    await mountPinnedTable(1000)

    expect(probedPinnedColumns()).toEqual(['name', 'actions'])
  })

  test('scroll along with the table when it is too narrow to leave room beside them', async () => {
    await mountPinnedTable(600)

    expect(probedPinnedColumns()).toEqual([])
  })

  test('lift the header of an open column panel above themselves', async () => {
    const user = userEvent.setup()
    await mountPinnedTable(1000)
    const nameHeader = screen.getByRole('columnheader', { name: /Name/ })
    expect(nameHeader.style.zIndex).toBe('3')

    await user.click(screen.getByRole('button', { name: 'Filter Name' }))

    expect(nameHeader.style.zIndex).toBe('4')
    expect(screen.getByRole('columnheader', { name: /Actions/ }).style.zIndex).toBe('3')
  })
})

describe('a table without pinned columns', () => {
  const UNPINNED_COLUMNS: ColumnDef<Row>[] = [
    { id: 'name', header: 'Name', enableSorting: false, minSize: 100, maxSize: 300 },
    { id: 'summary', header: 'Summary', enableSorting: false, minSize: 200 },
    { id: 'state', header: 'State', enableSorting: false, minSize: 80, maxSize: 120 }
  ]

  async function mountUnpinnedTable(columns: ColumnDef<Row>[]): Promise<Element> {
    const { container } = mountTable({ columns })
    await nextTick()
    deliverSize(1000, 600)
    await nextTick()
    return container
  }

  useFakeResizeObserver(FakeResizeObserver)

  const CAPPED_COLUMNS: ColumnDef<Row>[] = [
    { id: 'name', header: 'Name', enableSorting: false, minSize: 100, maxSize: 300 },
    { id: 'state', header: 'State', enableSorting: false, minSize: 80, maxSize: 120 }
  ]

  const table = (container: Element) => container.querySelector('table')!
  const colWidths = (container: Element) =>
    [...container.querySelectorAll('col')].map((col) => col.style.width)

  test('gives the capped columns their maximum and the rest to the uncapped one', async () => {
    const container = await mountUnpinnedTable(UNPINNED_COLUMNS)

    expect(colWidths(container)).toEqual([
      '300px',
      `${1000 - 4 * TABLE_BORDER_SPACING - 300 - 120}px`,
      '120px'
    ])
  })

  test('fills the container even when every column is capped', async () => {
    const container = await mountUnpinnedTable(CAPPED_COLUMNS)

    expect(colWidths(container)).toEqual(['300px', '120px'])
    expect(table(container).style.minWidth).toBe('100%')
  })
})

// Each row offers its own checkbox, so a test can read and change the selection per row.
function selectableRow({ row, tableRow }: Parameters<RowSlot>[0]): ReturnType<typeof h> {
  return h('td', [
    h('input', {
      type: 'checkbox',
      'aria-label': `select ${row.name}`,
      checked: tableRow.getIsSelected(),
      onChange: () => tableRow.toggleSelected()
    })
  ])
}

// A mouse click lands on the cell, not on the checkbox inside it.
test('a second click on the select-all cell clears every row', async () => {
  mountTable({ columns: COLUMNS_WITH_SELECT, row: selectableRow })
  await flushVirtualizer()
  const selectAllCell = screen.getByTitle('Select all rows')
  await userEvent.click(selectAllCell)
  expect(screen.getByRole('checkbox', { name: 'Select all rows' })).toHaveAttribute(
    'aria-checked',
    'true'
  )

  await userEvent.click(selectAllCell)

  for (const box of screen.getAllByRole('checkbox', { name: /^select host-/ })) {
    expect(box).not.toBeChecked()
  }
  expect(screen.getByRole('checkbox', { name: 'Select all rows' })).toHaveAttribute(
    'aria-checked',
    'false'
  )
})

test('header select-all reports a partial selection as indeterminate', async () => {
  mountTable({ columns: COLUMNS_WITH_SELECT, row: selectableRow })
  await flushVirtualizer()

  await userEvent.click(screen.getByRole('checkbox', { name: 'select host-1' }))

  expect(screen.getByRole('checkbox', { name: 'Select all rows' })).toHaveAttribute(
    'aria-checked',
    'mixed'
  )
})
