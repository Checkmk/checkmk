/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type * as intl from '@internationalized/date'
import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import {
  resizeObserverReporting,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { type PropType, type VNode, defineComponent, h, nextTick, onMounted, ref } from 'vue'

import GraphFigure from '@/graphing/components/GraphFigure/GraphFigure.vue'
import { useGlobalPin } from '@/graphing/composables/useGlobalPin'

// The mock stands in for the view-only renderer: the buttons replay its zoom/pan/reset/pin
// intent emits so the tests can drive the figure's interaction wiring.
vi.mock('@/graphing/components/TimeSeriesGraph', () => ({
  default: {
    inheritAttrs: false,
    props: [
      'panEnabled',
      'time_range',
      'view_time_range',
      'valueRange',
      'options',
      'pinEnabled',
      'pinTime',
      'binUnit',
      'minTimeRange',
      'highlightedMetricNames'
    ],
    emits: ['zoom', 'pan', 'reset', 'pinCreate', 'pinAction'],
    template: `<div data-testid="time-series-graph">
      <span data-testid="pan-enabled">{{ panEnabled }}</span>
      <span data-testid="value-range">{{ valueRange === null ? 'none' : valueRange.max }}</span>
      <span data-testid="y-axis">{{ options?.y_axis === null ? 'null' : 'set' }}</span>
      <span data-testid="y-axis-range">{{ options?.y_axis?.vertical_range?.max ?? 'none' }}</span>
      <span data-testid="y-axis-unit">{{ options?.y_axis?.unit?.notation ?? 'none' }}</span>
      <span data-testid="pin-enabled">{{ pinEnabled }}</span>
      <span data-testid="pin-time">{{ pinTime }}</span>
      <span data-testid="view-start">{{ view_time_range.start }}</span>
      <span data-testid="view-end">{{ view_time_range.end }}</span>
      <span data-testid="bin-unit">{{ binUnit }}</span>
      <span data-testid="min-time-range">{{ minTimeRange }}</span>
      <span data-testid="highlighted">{{ highlightedMetricNames?.join(',') }}</span>
      <button
        data-testid="emit-pan"
        @click="$emit('pan', { timeRange: { start: 500, end: 900, step: 60 } })"
      />
      <button
        data-testid="emit-pan-back-by-a-quarter"
        @click="
          $emit('pan', {
            timeRange: {
              start: view_time_range.start - (view_time_range.end - view_time_range.start) / 4,
              end: view_time_range.end - (view_time_range.end - view_time_range.start) / 4,
              step: 60
            }
          })
        "
      />
      <button
        data-testid="emit-value-zoom"
        @click="$emit('zoom', { timeRange: time_range, valueRange: { min: 0, max: 10 } })"
      />
      <button data-testid="emit-reset" @click="$emit('reset')" />
      <button data-testid="emit-pin-create" @click="$emit('pinCreate', { time: 1234 })" />
      <button data-testid="emit-pin-action" @click="$emit('pinAction', { time: 1234 })" />
    </div>`
  }
}))

// A figure that arms the pin loads and persists it; stubbed to keep these tests off the network.
vi.mock('@/graphing/composables/useGlobalPin', async () => {
  const { computed, ref } = await import('vue')
  const pinTimeState = ref<number | null>(null)
  const globalPin = {
    pinTime: computed(() => pinTimeState.value),
    ensurePinLoaded: vi.fn(),
    setPin: vi.fn((time: number) => {
      pinTimeState.value = time
    }),
    clearPin: vi.fn(() => {
      pinTimeState.value = null
    })
  }
  return { useGlobalPin: () => globalPin }
})

vi.mock('@internationalized/date', async (importOriginal) => {
  const actual = await importOriginal<typeof intl>()
  return { ...actual, getLocalTimeZone: () => 'UTC' }
})

// Keep the burger menu off the network: the composable would otherwise GET the context menu.
vi.mock('@/graphing/api/burgerMenu', () => ({
  loadMenu: vi.fn().mockResolvedValue([])
}))

const UNIT: components['schemas']['ApiUnitFormat'] = {
  notation: 'decimal',
  symbol: '',
  precision: { type: 'auto', digits: 2 },
  convertible: true
}

const REFRESH_INTERVAL_MS = 60_000

const FETCHED = {
  title: 'CPU utilization',
  metrics: [
    {
      metadata: { name: 'cpu', title: 'CPU utilization', unit: UNIT, color: '#ff0000' },
      render: { shape: 'area', stack: 'area', inverse: false },
      data_points: [1, 2, 3]
    }
  ],
  time_range: { start: 1_000, end: 2_000, step: 60 },
  horizontal_lines: [],
  warnings: [],
  errors: []
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let postSpy: any

useFakeResizeObserver(resizeObserverReporting(800, 200))

beforeEach(() => {
  // The mocked pin is a module-level singleton, so it has to be cleared between tests.
  useGlobalPin().clearPin()
  postSpy = vi.spyOn(client, 'POST')
  postSpy.mockResolvedValue({
    data: FETCHED,
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
})

afterEach(() => {
  vi.useRealTimers()
})

const loadingIcon = (): Element | null =>
  document.querySelector('.graphing-graph-figure__loading-icon')

const DEFINITION = '{"graphs": []}'

function renderFigure(
  props: Record<string, unknown> = {},
  slots: Record<string, (props: never) => VNode> = {}
) {
  return render(GraphFigure, {
    props: {
      source: { type: 'definition', internal: DEFINITION },
      timerange: { type: 'age', hours: 4 },
      ...props
    },
    slots
  })
}

function fetchSource(
  fetch: unknown,
  key = DEFINITION,
  binUnit: string | null = null
): Record<string, unknown> {
  return { source: { type: 'fetch', key, fetch, binUnit } }
}

const requestedSteps = (): number[] =>
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  postSpy.mock.calls.map((call: any) => call[1].body.requested_time_range.step)

test('loads once, at the width it is first measured at', async () => {
  vi.stubGlobal('ResizeObserver', resizeObserverReporting(1_200, 200))
  // Eight days: the step depends on the width (234 s at 740 px, 152 s at 1140 px).
  renderFigure({ timerange: { type: 'age', hours: 8 * 24 } })

  await screen.findByTestId('time-series-graph')
  await new Promise((resolve) => setTimeout(resolve, 400))

  expect(requestedSteps()).toEqual([152])
})

test('loads nothing while it is too narrow to plot', async () => {
  vi.stubGlobal('ResizeObserver', resizeObserverReporting(50, 200))
  renderFigure()

  await nextTick()
  await nextTick()

  expect(postSpy).not.toHaveBeenCalled()
})

test('holds the loading icon back for a second while the fetch is pending', async () => {
  vi.useFakeTimers()
  postSpy.mockReturnValue(new Promise(() => {}))
  renderFigure()

  await nextTick()
  expect(loadingIcon()).not.toBeInTheDocument()
  expect(screen.queryByTestId('time-series-graph')).not.toBeInTheDocument()

  vi.advanceTimersByTime(1_000)
  await nextTick()
  expect(loadingIcon()).toBeInTheDocument()
  expect(screen.queryByTestId('time-series-graph')).not.toBeInTheDocument()
})

test('a fast load renders the graph without ever showing the loading icon', async () => {
  vi.useFakeTimers()
  renderFigure()

  // Flush the already-resolved fetch without reaching the one-second threshold.
  await vi.advanceTimersByTimeAsync(999)
  expect(screen.queryByTestId('time-series-graph')).toBeInTheDocument()
  expect(loadingIcon()).not.toBeInTheDocument()

  // The pending delay must have been cancelled, not merely outrun by the data.
  await vi.advanceTimersByTimeAsync(1_000)
  expect(loadingIcon()).not.toBeInTheDocument()
})

test('renders the graph once data arrives', async () => {
  renderFigure()
  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
})

test('states a readable headline over the technical detail when the fetch fails', async () => {
  postSpy.mockRejectedValue(new Error('crash'))
  renderFigure()

  expect(await screen.findByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(screen.getByText('crash')).toBeInTheDocument()
  expect(loadingIcon()).not.toBeInTheDocument()
})

test('retrying after a failure refetches and restores the graph', async () => {
  postSpy.mockRejectedValue(new Error('crash'))
  renderFigure()
  await screen.findByRole('button', { name: 'Retry' })

  postSpy.mockResolvedValue({
    data: FETCHED,
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
  await fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
  expect(screen.queryByText('Graph data could not be loaded.')).not.toBeInTheDocument()
})

test('keeps the graph on screen when a refetch fails, stating the error over it', async () => {
  renderFigure()
  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()

  postSpy.mockRejectedValue(new Error('gone'))
  await fireEvent.click(screen.getByTestId('emit-pan'))
  await waitFor(() => expect(screen.getByText('gone')).toBeInTheDocument())

  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
})

test("reports the response's own per-metric errors alongside the graph", async () => {
  postSpy.mockResolvedValue({
    data: { ...FETCHED, errors: ['The data backend is not reachable.'] },
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
  renderFigure()

  expect(await screen.findByText('The data backend is not reachable.')).toBeInTheDocument()
  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
})

test("states the response's warnings as advisory, with no retry offered", async () => {
  postSpy.mockResolvedValue({
    data: { ...FETCHED, warnings: ['The query matched more than 100 time series.'] },
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
  renderFigure()

  const message = await screen.findByText('The query matched more than 100 time series.')
  expect(message.closest('.cmk-surface-notice')).toHaveClass('cmk-surface-notice--warning')
  // A retry would only reproduce the truncation, so none is offered.
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
})

test('states errors and warnings together, at the error severity', async () => {
  postSpy.mockResolvedValue({
    data: {
      ...FETCHED,
      errors: ['The data backend is not reachable.'],
      warnings: ['The query matched more than 100 time series.']
    },
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
  renderFigure()

  // One pill states both, so the advice is not dropped for arriving next to a failure.
  const message = await screen.findByText(
    'The data backend is not reachable. The query matched more than 100 time series.'
  )
  expect(message.closest('.cmk-surface-notice')).toHaveClass('cmk-surface-notice--error')
})

test('fetches the definition via fetch_data with the max consolidation', async () => {
  renderFigure()

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1))
  const body = postSpy.mock.calls[0][1].body
  expect(body.internal).toBe('{"graphs": []}')
  expect(body.consolidation_function).toBe('max')
  expect(body.combination_mode).toBeNull()
})

test('forwards the combination mode to fetch_data', async () => {
  renderFigure({ combinationMode: 'stacked' })

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1))
  expect(postSpy.mock.calls[0][1].body.combination_mode).toBe('stacked')
})

test('a fetch source replaces the default fetch', async () => {
  const fetchGraph = vi.fn().mockResolvedValue({
    title: FETCHED.title,
    metrics: FETCHED.metrics,
    timeRange: FETCHED.time_range,
    horizontalLines: []
  })

  renderFigure(fetchSource(fetchGraph))

  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
  expect(postSpy).not.toHaveBeenCalled()
  expect(fetchGraph).toHaveBeenCalledWith(
    expect.objectContaining({ consolidationFunction: 'max', combinationMode: null })
  )
})

test('a figure whose points are all null states that there is no data', async () => {
  const fetchGraph = vi.fn().mockResolvedValue({
    title: FETCHED.title,
    metrics: [{ ...FETCHED.metrics[0], data_points: [null, null, null] }],
    timeRange: FETCHED.time_range,
    horizontalLines: []
  })

  renderFigure(fetchSource(fetchGraph))

  expect(await screen.findByText('No data available')).toBeInTheDocument()
})

test('a pan away from an empty range waits for the new data before calling it empty', async () => {
  const empty = {
    title: FETCHED.title,
    metrics: [{ ...FETCHED.metrics[0], data_points: [null, null, null] }],
    timeRange: FETCHED.time_range,
    horizontalLines: []
  }
  let resolveSecond: (value: unknown) => void = () => {}
  const fetchGraph = vi
    .fn()
    .mockResolvedValueOnce(empty)
    .mockImplementationOnce(() => new Promise((resolve) => (resolveSecond = resolve)))

  renderFigure(fetchSource(fetchGraph))
  expect(await screen.findByText('No data available')).toBeInTheDocument()

  await fireEvent.click(screen.getByTestId('emit-pan'))
  await waitFor(() => expect(fetchGraph).toHaveBeenCalledTimes(2))

  expect(screen.queryByText('No data available')).not.toBeInTheDocument()

  // Suppressed only while the request is open: an empty answer states it again.
  resolveSecond(empty)
  expect(await screen.findByText('No data available')).toBeInTheDocument()
})

test.each([
  ['key', (fetch: unknown) => fetchSource(fetch, '{"graphs": ["other"]}')],
  ['combinationMode', (fetch: unknown) => ({ ...fetchSource(fetch), combinationMode: 'stacked' })]
])(
  'a pending refetch after a %s change does not call the new graph empty',
  async (_name, nextProps) => {
    const empty = {
      title: FETCHED.title,
      metrics: [{ ...FETCHED.metrics[0], data_points: [null, null, null] }],
      timeRange: FETCHED.time_range,
      horizontalLines: []
    }
    // A prop change drives both the definition watch and the range watch, so the count is not fixed;
    // every request after the first stays open.
    const fetchGraph = vi
      .fn()
      .mockResolvedValueOnce(empty)
      .mockImplementation(() => new Promise(() => {}))

    const { rerender } = renderFigure(fetchSource(fetchGraph))
    expect(await screen.findByText('No data available')).toBeInTheDocument()

    // Same time range, different request: the stale response does not describe it.
    await rerender({ timerange: { type: 'age', hours: 4 }, ...nextProps(fetchGraph) })
    await waitFor(() => expect(fetchGraph.mock.calls.length).toBeGreaterThan(1))

    expect(screen.queryByText('No data available')).not.toBeInTheDocument()
  }
)

test('states a refetch failure inside the plot it covers', async () => {
  renderFigure()
  await screen.findByTestId('time-series-graph')

  postSpy.mockRejectedValue(new Error('gone'))
  await fireEvent.click(screen.getByTestId('emit-pan'))

  const pill = await screen.findByText('Graph data could not be loaded.')
  const plot = document.querySelector('.graphing-graph-figure__graph')
  // The compact legend sits below the plot, so a figure-level notice would ride too low.
  expect(plot!.contains(pill)).toBe(true)
})

test('a failed fetch outranks the no-data message', async () => {
  const fetchGraph = vi.fn().mockRejectedValue(new Error('livestatus is down'))

  renderFigure(fetchSource(fetchGraph))

  expect(await screen.findByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(screen.queryByText('No data available')).not.toBeInTheDocument()
})

test('a pan fetches the panned window over the requested span', async () => {
  renderFigure()
  await screen.findByTestId('time-series-graph')

  await fireEvent.click(screen.getByTestId('emit-pan'))

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
  const { start, end } = postSpy.mock.calls[1][1].body.requested_time_range
  expect({ start, end }).toEqual({ start: 500, end: 500 + 4 * 3600 })
})

test('keeps drawing the window on screen while the panned one is fetched', async () => {
  renderFigure()
  const drawnStart = (await screen.findByTestId('view-start')).textContent
  postSpy.mockReturnValueOnce(new Promise(() => {}))

  await fireEvent.click(screen.getByTestId('emit-pan'))

  expect(screen.getByTestId('view-start')).toHaveTextContent(drawnStart!)
})

test('a pan reports the panned window to the host', async () => {
  const { emitted } = renderFigure()
  await screen.findByTestId('time-series-graph')

  await fireEvent.click(screen.getByTestId('emit-pan'))

  expect(emitted('commitTimeRange')).toEqual([[{ start: 500, end: 500 + 4 * 3600 }]])
})

test('a reset after a pan re-resolves the configured range', async () => {
  renderFigure()
  await screen.findByTestId('time-series-graph')
  await fireEvent.click(screen.getByTestId('emit-pan'))
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))

  await fireEvent.click(screen.getByTestId('emit-reset'))

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(3))
  // The configured range ("last 4 hours") resolves relative to now, far past the panned window.
  const requestedRange = postSpy.mock.calls[2][1].body.requested_time_range
  expect(requestedRange.end).toBeGreaterThan(900)
})

const requestedWindow = (call: number) => {
  const { start, end } = postSpy.mock.calls[call][1].body.requested_time_range
  return { start, end }
}

test("a host's window replaces the configured range", async () => {
  renderFigure({ requestedTimeRange: { start: 100, end: 200 } })

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1))
  expect(requestedWindow(0)).toEqual({ start: 100, end: 200 })
})

test('a new host window is fetched', async () => {
  const { rerender } = renderFigure({ requestedTimeRange: { start: 100, end: 200 } })
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1))

  await rerender({ requestedTimeRange: { start: 300, end: 400 } })

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
  expect(requestedWindow(1)).toEqual({ start: 300, end: 400 })
})

test("a figure following its host's window runs no refresh timer of its own", async () => {
  vi.useFakeTimers()
  renderFigure({ requestedTimeRange: { start: 100, end: 200 } })
  await vi.advanceTimersByTimeAsync(1)

  await vi.advanceTimersByTimeAsync(REFRESH_INTERVAL_MS)

  expect(postSpy).toHaveBeenCalledTimes(1)
})

test('a peak zoom outlives the refresh timer re-fetching the same window', async () => {
  vi.useFakeTimers()
  renderFigure()
  await vi.advanceTimersByTimeAsync(1)
  await fireEvent.click(screen.getByTestId('emit-value-zoom'))
  expect(screen.getByTestId('value-range')).toHaveTextContent('10')

  await vi.advanceTimersByTimeAsync(REFRESH_INTERVAL_MS)

  expect(postSpy).toHaveBeenCalledTimes(2)
  expect(screen.getByTestId('value-range')).toHaveTextContent('10')
})

test('a peak zoom ends when the dashboard configures another range', async () => {
  const { rerender } = renderFigure()
  await screen.findByTestId('time-series-graph')
  await fireEvent.click(screen.getByTestId('emit-value-zoom'))
  expect(screen.getByTestId('value-range')).toHaveTextContent('10')

  await rerender({ timerange: { type: 'age', hours: 8 } })

  await waitFor(() => expect(screen.getByTestId('value-range')).toHaveTextContent('none'))
})

test('carries no context view but keeps panning enabled', async () => {
  renderFigure()
  await screen.findByTestId('time-series-graph')

  expect(document.querySelector('.graphing-graph-brush')).not.toBeInTheDocument()
  expect(screen.getByTestId('pan-enabled')).toHaveTextContent('true')
})

test('shows the timestamp only when requested', async () => {
  const { unmount } = renderFigure({ showTimestamp: true })
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-timestamp')).toBeInTheDocument()
  unmount()

  renderFigure()
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-timestamp')).not.toBeInTheDocument()
})

test('shows the compact legend when requested', async () => {
  renderFigure({ legend: 'compact' })
  await screen.findByTestId('time-series-graph')
  // The compact legend middle-truncates names into head/tail spans; the full title
  // is carried by the series' title attribute.
  expect(screen.getByTitle('CPU utilization')).toBeInTheDocument()
  expect(document.querySelector('.graphing-graph-legend-compact')).toBeInTheDocument()
})

test('shows the extended legend with the series statistics when requested', async () => {
  renderFigure({ legend: 'extended' })
  await screen.findByTestId('time-series-graph')
  expect(screen.getByText('CPU utilization')).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'Average' })).toBeInTheDocument()
})

function renderPinnableExtendedFigure(showPin: boolean) {
  return renderFigure({
    legend: 'extended',
    showPin,
    requestedTimeRange: { start: 1_000, end: 2_000 }
  })
}

test('the extended legend adds a column for a pin in the drawn window', async () => {
  useGlobalPin().setPin(1_120)
  renderPinnableExtendedFigure(true)

  await screen.findByRole('columnheader', { name: 'Pinned: 1970-01-01 00:18' })
  const cells = screen.getByRole('row', { name: /CPU utilization/ }).querySelectorAll('td')
  expect([...cells].at(-1)).toHaveTextContent('2')
})

test('the extended legend of a pinnable figure shows the pinned date above its table', async () => {
  useGlobalPin().setPin(1_120)
  renderPinnableExtendedFigure(true)

  expect(await screen.findByText('Pinned date: 1970-01-01')).toBeInTheDocument()
})

test('the extended legend of a figure without the pin adds no column for a pin in its window', async () => {
  useGlobalPin().setPin(1_120)
  renderPinnableExtendedFigure(false)

  await screen.findByRole('columnheader', { name: 'Average' })
  expect(screen.queryByRole('columnheader', { name: /^Pinned:/ })).not.toBeInTheDocument()
})

test('the extended legend of a figure without the pin reserves no pinned date row', async () => {
  useGlobalPin().setPin(1_120)
  const { container } = renderPinnableExtendedFigure(false)

  await screen.findByRole('columnheader', { name: 'Average' })
  expect(container.querySelector('.graphing-graph-legend__pinned-date')).toBeNull()
})

test('removing the pin in the extended legend clears it', async () => {
  useGlobalPin().setPin(1_120)
  renderPinnableExtendedFigure(true)

  await fireEvent.click(await screen.findByRole('button', { name: 'Remove pin' }))

  expect(useGlobalPin().clearPin).toHaveBeenCalled()
  expect(screen.queryByRole('columnheader', { name: /^Pinned:/ })).not.toBeInTheDocument()
})

test('draws no legend by default', async () => {
  renderFigure()
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-legend-compact')).not.toBeInTheDocument()
  expect(document.querySelector('.graphing-graph-legend')).not.toBeInTheDocument()
})

test('shows the burger menu only when requested and there is an add-to target', async () => {
  const addTo = { type: 'pnpgraph', specification: {}, internal: '{"graphs":[]}' }
  const first = renderFigure({ showBurgerMenu: true, addTo })
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-burger-menu')).toBeInTheDocument()
  first.unmount()

  // Enabled but no add-to target: nothing to act on, so no menu.
  const second = renderFigure({ showBurgerMenu: true, addTo: null })
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-burger-menu')).not.toBeInTheDocument()
  second.unmount()

  renderFigure()
  await screen.findByTestId('time-series-graph')
  expect(document.querySelector('.graphing-graph-burger-menu')).not.toBeInTheDocument()
})

type ActionsProps = {
  metrics: { metadata: { name: string } }[]
  timeRange: object
  setShown: (shown: boolean) => void
  highlight: (metricNames: string[]) => void
}

/** Header actions that tell the figure on mounting whether they show anything, and what to
 * highlight. */
function headerActions(shown = true, highlighted: string[] = []) {
  const actions = defineComponent({
    props: {
      metrics: { type: Array as PropType<ActionsProps['metrics']>, required: true },
      timeRange: { type: Object, required: true },
      setShown: { type: Function as PropType<ActionsProps['setShown']>, required: true },
      highlight: { type: Function as PropType<ActionsProps['highlight']>, required: true }
    },
    setup(props) {
      onMounted(() => {
        props.setShown(shown)
        props.highlight(highlighted)
      })
      return () =>
        h('span', { 'data-testid': 'header-actions' }, [
          props.metrics.map((metric) => metric.metadata.name).join(','),
          ` ${JSON.stringify(props.timeRange)}`
        ])
    }
  })
  return { 'header-actions': (props: ActionsProps) => h(actions, props) }
}

describe('the header actions of the embedding component', () => {
  const actions = headerActions()

  test('show in a header of their own', async () => {
    renderFigure({}, actions)

    await screen.findByTestId('time-series-graph')
    expect(document.querySelector('.graphing-graph-figure__header')).toContainElement(
      screen.getByTestId('header-actions')
    )
    expect(screen.getByTestId('header-actions')).toBeVisible()
  })

  test('leave the header hidden while they show nothing', async () => {
    renderFigure({}, headerActions(false))

    await screen.findByTestId('time-series-graph')
    expect(screen.getByTestId('header-actions')).not.toBeVisible()
  })

  test('show once the embedding component starts to give them', async () => {
    const withActions = ref(false)
    render(
      defineComponent({
        setup: () => () =>
          h(
            GraphFigure,
            {
              source: { type: 'definition', internal: DEFINITION },
              timerange: { type: 'age', hours: 4 }
            },
            withActions.value ? actions : {}
          )
      })
    )
    await screen.findByTestId('time-series-graph')

    withActions.value = true

    await waitFor(() => expect(screen.getByTestId('header-actions')).toBeVisible())
  })

  test('are handed the drawn metrics and the shown window', async () => {
    renderFigure({}, actions)
    await screen.findByTestId('time-series-graph')

    await fireEvent.click(screen.getByTestId('emit-pan'))

    expect(screen.getByTestId('header-actions')).toHaveTextContent(
      `cpu ${JSON.stringify({ start: 500, end: 500 + 4 * 3600 })}`
    )
  })

  test('highlight the metrics they name in the graph', async () => {
    renderFigure({}, headerActions(true, ['cpu']))

    await screen.findByTestId('time-series-graph')

    await waitFor(() => expect(screen.getByTestId('highlighted')).toHaveTextContent('cpu'))
  })
})

test('a figure without the pin never arms it', async () => {
  renderFigure()

  await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
  expect(screen.getByTestId('pin-enabled')).toHaveTextContent('false')
  expect(useGlobalPin().ensurePinLoaded).not.toHaveBeenCalled()
})

test('a pin-enabled figure arms the renderer and loads the persisted pin', async () => {
  renderFigure({ showPin: true })

  await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
  expect(screen.getByTestId('pin-enabled')).toHaveTextContent('true')
  expect(useGlobalPin().ensurePinLoaded).toHaveBeenCalled()
})

test('a pin placed in the renderer is persisted and handed back to it', async () => {
  renderFigure({ showPin: true })

  await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
  await fireEvent.click(screen.getByTestId('emit-pin-create'))

  expect(useGlobalPin().setPin).toHaveBeenCalledWith(1234)
  expect(screen.getByTestId('pin-time')).toHaveTextContent('1234')
})

test('acting on the placed pin clears it', async () => {
  renderFigure({ showPin: true })

  await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
  await fireEvent.click(screen.getByTestId('emit-pin-create'))
  await fireEvent.click(screen.getByTestId('emit-pin-action'))

  expect(useGlobalPin().clearPin).toHaveBeenCalled()
  expect(screen.getByTestId('pin-time')).toBeEmptyDOMElement()
})

// The marker stands above the graph area. jsdom lays nothing out, so these assert the rules
// that make the room for it rather than the geometry, which needs a browser.
describe('room for the pin marker', () => {
  const header = (): Element | null => document.querySelector('.graphing-graph-figure__header')
  const figure = (): Element | null => document.querySelector('.graphing-graph-figure')

  test('a header widens its gap so the marker clears it', async () => {
    renderFigure({ showPin: true, showTimestamp: true })

    await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
    expect(header()).toHaveClass('graphing-graph-figure__header--pin-gap')
    expect(figure()).not.toHaveClass('graphing-graph-figure--pin-overhang')
  })

  test('with no header the figure reserves the overhang itself', async () => {
    renderFigure({ showPin: true })

    await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
    expect(header()).not.toBeInTheDocument()
    expect(figure()).toHaveClass('graphing-graph-figure--pin-overhang')
  })

  test('header actions showing nothing leave the overhang to the figure', async () => {
    renderFigure({ showPin: true }, headerActions(false))

    await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
    expect(figure()).toHaveClass('graphing-graph-figure--pin-overhang')
  })

  test('a figure without the pin reserves nothing', async () => {
    renderFigure({ showTimestamp: true })

    await waitFor(() => expect(screen.getByTestId('time-series-graph')).toBeInTheDocument())
    expect(header()).not.toHaveClass('graphing-graph-figure__header--pin-gap')
    expect(figure()).not.toHaveClass('graphing-graph-figure--pin-overhang')
  })
})

test("merges a unit-less y-axis prop's explicit range with the metric-derived unit", async () => {
  // The prop carries only the explicit range; the unit must be filled in from the metric.
  renderFigure({ yAxis: { vertical_range: { type: 'fixed', min: 1, max: 5 } } })
  await screen.findByTestId('time-series-graph')

  expect(screen.getByTestId('y-axis')).toHaveTextContent('set')
  expect(screen.getByTestId('y-axis-range')).toHaveTextContent('5')
  expect(screen.getByTestId('y-axis-unit')).toHaveTextContent('decimal')
})

test('omits the y-axis entirely when the prop has no unit and no metric supplies one', async () => {
  postSpy.mockResolvedValue({
    data: { ...FETCHED, metrics: [] },
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)

  renderFigure({ yAxis: { vertical_range: { type: 'fixed', min: 1, max: 5 } } })
  await screen.findByTestId('time-series-graph')

  // No unit from the prop and none from a metric: the guard yields null, not a unit-less axis.
  expect(screen.getByTestId('y-axis')).toHaveTextContent('null')
})

describe('a figure of bar metrics', () => {
  const NOW = Date.parse('2026-01-01T10:37:00Z') / 1000
  const HOUR = 3600

  const hourlyBars = vi.fn((params: { fetchWindow: { start: number; end: number } }) =>
    Promise.resolve({
      title: '',
      metrics: [
        {
          ...FETCHED.metrics[0],
          render: { shape: 'bar', stack: null, aggregation: 'sum', inverse: false },
          data_points: [1, 2, 3, 4, 5]
        }
      ],
      timeRange: { start: params.fetchWindow.start, end: params.fetchWindow.end, step: HOUR },
      horizontalLines: [],
      shadedRegions: [],
      errors: [],
      warnings: []
    })
  )

  beforeEach(() => {
    vi.useFakeTimers({ now: NOW * 1000, toFake: ['Date'] })
    hourlyBars.mockClear()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  function renderBarFigure() {
    renderFigure({
      ...fetchSource(hourlyBars, DEFINITION, 'hour'),
      timerange: { type: 'age', hours: 4 }
    })
  }

  test('fetches whole local bins on the step that meets their edges', async () => {
    renderBarFigure()

    await waitFor(() => expect(hourlyBars).toHaveBeenCalled())
    expect(hourlyBars.mock.calls[0]![0].fetchWindow).toEqual({
      start: NOW - 4 * HOUR - 37 * 60,
      end: NOW + 23 * 60,
      step: HOUR
    })
  })

  test('starts at the bin that holds the requested start and ends in the open bin', async () => {
    renderBarFigure()

    expect(await screen.findByTestId('view-start')).toHaveTextContent(
      String(NOW - 4 * HOUR - 37 * 60)
    )
    expect(screen.getByTestId('view-end')).toHaveTextContent(String(NOW))
  })

  test('keeps the requested span when a pan moves the view off a bin edge', async () => {
    renderBarFigure()
    await screen.findByTestId('view-start')

    await fireEvent.click(screen.getByTestId('emit-pan-back-by-a-quarter'))

    await waitFor(() => expect(hourlyBars).toHaveBeenCalledTimes(2))
    expect(hourlyBars.mock.calls[1]![0].fetchWindow).toEqual({
      start: NOW - 6 * HOUR - 37 * 60,
      end: NOW - HOUR - 37 * 60,
      step: HOUR
    })
  })

  test('bins the bars by the unit and zooms no deeper than one bin', async () => {
    renderBarFigure()

    expect(await screen.findByTestId('bin-unit')).toHaveTextContent('hour')
    expect(screen.getByTestId('min-time-range')).toHaveTextContent(String(HOUR))
  })
})
