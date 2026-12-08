/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { CalendarDateTime, toZoned } from '@internationalized/date'
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/vue'
import type { DateTimeRange } from 'cmk-ui-library/components/date-time'
import { useProvideFilterDefinitions } from 'cmk-ui-library/components/filter'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'

import { useGlobalTimeRange } from '@/graphing/GlobalTimePicker/globalTimeState'
import type { UnitFormat } from '@/graphing/components/TimeSeriesGraph'
import { useGlobalPin } from '@/graphing/composables/useGlobalPin'
import type { CustomGraphObject } from '@/graphing/designer/api'
import type { CalculationPlacement } from '@/graphing/designer/calculation'
import DesignerBody from '@/graphing/designer/components/DesignerBody.vue'
import { useGraphItems } from '@/graphing/designer/composables/useGraphItems'
import { fromApiDataSource } from '@/graphing/designer/drafts'
import type { ApiDataSource, ApiDataSourceInput, ItemId } from '@/graphing/designer/types'
import type { RowIssue } from '@/graphing/designer/validation'

import { filterDefinitions } from '../fixtures'

// The designer's burger menu loads its groups on mount; this component test doesn't exercise it.
vi.mock('@/graphing/api/burgerMenu', () => ({ loadMenu: vi.fn().mockResolvedValue([]) }))

const PAN_SECONDS = 1800
const PAN_REFETCH_TIMEOUT_MS = 2000
const PAST_WINDOW: DateTimeRange = {
  from: toZoned(new CalendarDateTime(2026, 3, 15, 10, 0), 'Europe/Berlin', 'compatible'),
  to: toZoned(new CalendarDateTime(2026, 3, 15, 11, 0), 'Europe/Berlin', 'compatible')
}

vi.mock('@/graphing/components/TimeSeriesGraph', () => ({
  default: {
    inheritAttrs: false,
    props: ['metrics', 'highlightedMetricNames', 'panEnabled', 'view_time_range', 'options'],
    emits: ['pan', 'reset', 'update:valueResolution'],
    template: `<div data-testid="time-series-graph">
      <span data-testid="drawn">{{ metrics.map((m) => m.metadata.title).join(',') }}</span>
      <span data-testid="highlighted">{{ highlightedMetricNames.join(',') }}</span>
      <span data-testid="pan-enabled">{{ panEnabled }}</span>
      <span data-testid="axis-unit">{{ options.y_axis?.unit?.symbol ?? '' }}</span>
      <span data-testid="axis-range">{{ options.y_axis?.vertical_range?.max ?? '' }}</span>
      <span data-testid="curve-units">{{
        metrics.map((m) => m.metadata.unit.symbol).join(',')
      }}</span>
      <button
        data-testid="report-value-resolution"
        @click="$emit('update:valueResolution', 0.005)"
      />
      <button data-testid="reset" @click="$emit('reset')" />
      <button
        data-testid="pan-back"
        @click="$emit('pan', {
          timeRange: {
            start: view_time_range.start - PAN_SECONDS,
            end: view_time_range.end - PAN_SECONDS,
            step: view_time_range.step
          }
        })"
      />
    </div>`,
    setup: () => ({ PAN_SECONDS })
  }
}))

vi.mock('@/graphing/api/graphPin', () => ({
  loadGraphPin: () => Promise.resolve(null),
  saveGraphPin: () => Promise.resolve()
}))

const PALETTE = ['#28a2f3', '#ff8400']

function rrdSource(id: string): unknown {
  return {
    type: 'rrd_metric',
    id,
    title: id,
    line_type: 'line',
    mirrored: false,
    visible: true,
    color: '#28a2f3',
    host_name: 'my-host',
    service_name: 'CPU utilization',
    metric_name: 'util',
    consolidation: 'avg'
  }
}

function rrdQuerySource(id: string): unknown {
  return {
    type: 'rrd_query',
    id,
    title: id,
    line_type: 'line',
    mirrored: false,
    visible: true,
    context: {
      hostregex: { host_regex: 'my-host' },
      serviceregex: { service_regex: 'CPU utilization' }
    },
    metric_name: 'util',
    consolidation: 'avg'
  }
}

function formulaSource(id: string, ast: unknown): unknown {
  return {
    type: 'rrd_formula',
    id,
    title: id,
    line_type: 'line',
    mirrored: false,
    visible: true,
    color: '#ec48b6',
    ast
  }
}

// A telemetry_metrics source in the API's nested wire shape, not the designer's flat one.
function telemetryMetricsSource(
  id: string,
  consolidationFunction: unknown = {
    type: 'histogram',
    function: 'histogram_quantile',
    lookback_seconds: 300,
    percentile: 95
  }
): unknown {
  return {
    type: 'telemetry_metrics',
    id,
    title: id,
    line_type: 'line',
    mirrored: false,
    visible: true,
    metric_name: 'span.latency',
    attribute_filter: { type: 'and', conjuncts: [] },
    consolidation_function: consolidationFunction
  }
}

function graphObject(dataSources: unknown[] = [rrdSource('A'), rrdSource('B')]): CustomGraphObject {
  return {
    domainType: 'custom_graph',
    id: 'my_graph',
    title: 'My graph',
    links: [],
    extensions: {
      owner: 'me',
      is_editable: true,
      metadata: {
        description: '',
        topic: 'my_workplace',
        sort_index: 99,
        hidden: false,
        is_show_more: false,
        public: { type: 'private' }
      },
      content: {
        graph_options: {
          unit: { type: 'first_entry_with_unit' },
          explicit_vertical_range: { type: 'auto' },
          omit_zero_metrics: false
        },
        data_sources: dataSources
      }
    }
  } as unknown as CustomGraphObject
}

const siUnit = (symbol: string): UnitFormat => ({
  notation: 'si',
  symbol,
  precision: { type: 'auto', digits: 2 }
})

function metric(
  sourceId: string,
  name: string,
  title: string,
  dataPoints: number[] = [1, 2],
  unit: UnitFormat = {
    notation: 'decimal',
    symbol: '',
    precision: { type: 'auto', digits: 2 },
    convertible: false
  }
): unknown {
  return {
    source_id: sourceId,
    metadata: {
      name,
      title,
      unit,
      color: '#28a2f3'
    },
    render: { shape: 'line', inverse: false },
    data_points: dataPoints
  }
}

/** The fetch_data POST returns two series, one per (visible) data source. */
function fetchDataResponse(
  metrics: unknown[] = [metric('A', 'metric-a', 'CPU'), metric('B', 'metric-b', 'Memory')]
): unknown {
  return {
    data: {
      time_range: { start: 0, end: 3600, step: 60 },
      metrics,
      group_titles: [],
      horizontal_lines: [],
      warnings: [],
      errors: []
    },
    error: undefined,
    response: new Response(null, { status: 200 })
  }
}

beforeEach(() => {
  useGlobalTimeRange().setActiveTimeRange(null, 'time_picker')
  // The pin is a module-level singleton, so it has to be cleared between tests.
  useGlobalPin().clearPin()
  vi.spyOn(client, 'POST').mockResolvedValue(fetchDataResponse())
})

function echoingPostSpy(answer: unknown = fetchDataResponse()) {
  const postSpy = vi.spyOn(client, 'POST')
  postSpy.mockImplementation(async (_path: unknown, options: unknown) => {
    const response = answer as { data: Record<string, unknown> }
    const { requested_time_range: requested } = (
      options as { body: { requested_time_range: unknown } }
    ).body
    return { ...response, data: { ...response.data, time_range: requested } } as never
  })
  return postSpy
}

function requestedRangeOf(call: unknown[]): { start: number; end: number; step: number } {
  return (
    call[1] as { body: { requested_time_range: { start: number; end: number; step: number } } }
  ).body.requested_time_range
}

function bodyProps(graph: CustomGraphObject = graphObject()) {
  const store = useGraphItems(PALETTE)
  store.replaceAll(graph.extensions.content.data_sources.map(fromApiDataSource))
  return {
    store,
    graphOptions: graph.extensions.content.graph_options,
    title: 'My graph',
    graphName: 'my_graph',
    mode: 'edit' as 'view' | 'edit',
    calculationPlacement: 'slideout' as CalculationPlacement,
    thresholds: { warning: '#ffd000', critical: '#ff3232' },
    telemetryMetricsAvailable: false,
    createServicesAvailable: true,
    telemetryMetricsDefaultTitle: '$METRIC_NAME$ - $SERIES_ID$',
    titleMacros: [],
    issuesByRow: new Map<ItemId, RowIssue[]>()
  }
}

function renderBody(
  mode: 'view' | 'edit',
  overrides: {
    displaySettings?: boolean
    calculationPlacement?: CalculationPlacement
    graph?: CustomGraphObject
    issuesByRow?: ReadonlyMap<ItemId, RowIssue[]>
    telemetryMetricsAvailable?: boolean
    isEmbedded?: boolean
  } = {}
) {
  const { graph, ...rest } = overrides
  const props = { ...bodyProps(graph), mode, ...rest }
  const events = {
    'onUpdate:displaySettings': vi.fn(),
    onUpdateGraphOptions: vi.fn()
  }
  const activeMode = ref(mode)
  const harness = defineComponent({
    setup() {
      useProvideFilterDefinitions({ definitions: filterDefinitions, groups: {} })
      return () => h(DesignerBody, { ...props, ...events, mode: activeMode.value })
    }
  })
  return {
    ...render(harness),
    props,
    events,
    setMode: (next: 'view' | 'edit') => {
      activeMode.value = next
    }
  }
}

test('a preview whose fetch resolved no series states that there is no data', async () => {
  const response = fetchDataResponse() as {
    data: { metrics: { data_points: unknown }[] } & Record<string, unknown>
  }
  const withoutPoints = response.data.metrics.map((series) => ({
    ...series,
    data_points: [null, null, null]
  }))
  vi.spyOn(client, 'POST').mockResolvedValue({
    ...response,
    data: { ...response.data, metrics: withoutPoints }
  })

  renderBody('view')

  expect(await screen.findByText('No data available')).toBeInTheDocument()
})

test('hiding a metric in the detached view-mode legend removes it from the preview', async () => {
  renderBody('view')

  const chart = await screen.findByTestId('time-series-graph')
  await waitFor(() => expect(chart).toHaveTextContent('CPU'))
  expect(chart).toHaveTextContent('Memory')

  await fireEvent.click(screen.getByRole('button', { name: 'CPU' }))
  await waitFor(() => expect(chart).not.toHaveTextContent('CPU'))
  expect(chart).toHaveTextContent('Memory')
})

/** Two series the unit's own precision prints identically; only a finer resolution tells apart. */
function closeValuesResponse(): unknown {
  return fetchDataResponse([
    metric('A', 'metric-a', 'CPU', [0.196]),
    metric('B', 'metric-b', 'Memory', [0.198])
  ])
}

/** The stat cells that close a legend or appearance row. */
function statsOfRow(title: string, scope: HTMLElement = document.body): string[] {
  const row = within(scope).getByText(title).closest('tr')!
  return [...row.querySelectorAll('td')].slice(-4).map((cell) => cell.textContent!.trim())
}

test('the detached view-mode legend prints values at the resolution the preview reports', async () => {
  echoingPostSpy(closeValuesResponse())
  renderBody('view')
  await waitFor(() => expect(drawnTitles()).toBe('CPU,Memory'))
  expect(statsOfRow('CPU')).toEqual(statsOfRow('Memory'))

  await fireEvent.click(screen.getByTestId('report-value-resolution'))

  await waitFor(() => expect(statsOfRow('CPU')).not.toEqual(statsOfRow('Memory')))
})

test('the detached view-mode legend shows the values at a pin in the preview window', async () => {
  useGlobalTimeRange().setActiveTimeRange(PAST_WINDOW, 'time_picker')
  const postSpy = echoingPostSpy()
  renderBody('view')
  await waitFor(() => expect(drawnTitles()).toBe('CPU,Memory'))

  const served = requestedRangeOf(postSpy.mock.calls[0]!)
  useGlobalPin().setPin(served.start + 2 * served.step)

  expect(await screen.findByRole('columnheader', { name: /^Pinned:/ })).toBeInTheDocument()
  const cells = screen.getByText('CPU').closest('tr')!.querySelectorAll('td')
  expect([...cells].at(-1)).toHaveTextContent('2')
})

test('removing the pin in the detached view-mode legend clears it', async () => {
  useGlobalTimeRange().setActiveTimeRange(PAST_WINDOW, 'time_picker')
  const postSpy = echoingPostSpy()
  renderBody('view')
  await waitFor(() => expect(drawnTitles()).toBe('CPU,Memory'))
  const served = requestedRangeOf(postSpy.mock.calls[0]!)
  useGlobalPin().setPin(served.start + 2 * served.step)

  await fireEvent.click(await screen.findByRole('button', { name: 'Remove pin' }))

  expect(useGlobalPin().pinTime.value).toBeNull()
  expect(screen.queryByRole('columnheader', { name: /^Pinned:/ })).not.toBeInTheDocument()
})

test('the appearance table prints values at the resolution the preview reports', async () => {
  echoingPostSpy(closeValuesResponse())
  renderBody('edit')
  await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))
  await waitFor(() => expect(drawnTitles()).toBe('CPU,Memory'))
  const table = screen.getByRole('tabpanel')
  expect(statsOfRow('CPU', table)).toEqual(statsOfRow('Memory', table))

  await fireEvent.click(screen.getByTestId('report-value-resolution'))

  await waitFor(() => expect(statsOfRow('CPU', table)).not.toEqual(statsOfRow('Memory', table)))
})

test('hovering a metric in the detached legend highlights it in the preview', async () => {
  renderBody('view')

  await waitFor(() => expect(screen.getByTestId('drawn')).toHaveTextContent('CPU'))
  expect(screen.getByTestId('highlighted').textContent).toBe('')

  const cpuRow = screen.getByText('CPU').closest('tr')!
  await fireEvent.mouseEnter(cpuRow)
  expect(screen.getByTestId('highlighted')).toHaveTextContent('metric-a')

  await fireEvent.mouseLeave(cpuRow)
  expect(screen.getByTestId('highlighted').textContent).toBe('')
})

test("the graph's own unit and range label the preview's axis", async () => {
  const graph = graphObject()
  graph.extensions.content.graph_options.unit = {
    type: 'custom',
    notation: { notation: 'si', symbol: 'W' },
    precision: { type: 'strict', digits: 0 }
  }
  graph.extensions.content.graph_options.explicit_vertical_range = {
    type: 'fixed',
    lower: 0,
    upper: 100
  }
  renderBody('view', { graph })

  await waitFor(() => expect(screen.getByTestId('drawn')).toHaveTextContent('CPU'))
  expect(screen.getByTestId('axis-unit')).toHaveTextContent('W')
  expect(screen.getByTestId('axis-range')).toHaveTextContent('100')
  expect(screen.getByTestId('curve-units').textContent).toBe(',')
})

test('an unconfigured axis is left to the drawn metrics', async () => {
  renderBody('view')

  await waitFor(() => expect(screen.getByTestId('drawn')).toHaveTextContent('CPU'))
  expect(screen.getByTestId('axis-unit').textContent).toBe('')
  expect(screen.getByTestId('axis-range').textContent).toBe('')
})

test('view mode renders the legend beneath the preview, not the config tabs', async () => {
  const { container } = renderBody('view')

  await waitFor(() => expect(screen.getByTestId('time-series-graph')).toHaveTextContent('CPU'))
  expect(container.querySelector('.graphing-graph-legend')).not.toBeNull()
  expect(screen.queryByRole('tab')).toBeNull()
})

test('a source the rules reject is left out of the preview request', async () => {
  const postSpy = vi.spyOn(client, 'POST')
  postSpy.mockResolvedValue(fetchDataResponse())
  const outOfRange = telemetryMetricsSource('B', {
    type: 'histogram',
    function: 'histogram_quantile',
    lookback_seconds: 300,
    percentile: 500
  })
  renderBody('edit', { graph: graphObject([rrdSource('A'), outOfRange]) })

  await waitFor(() => expect(postSpy).toHaveBeenCalled())

  const sent = postSpy.mock.calls[0]![1] as {
    body: { content: { data_sources: { id: string }[] } }
  }
  expect(sent.body.content.data_sources.map((source) => source.id)).toEqual(['A'])
})

test('edit mode renders the config tabs beneath the preview, not the legend', async () => {
  const { container } = renderBody('edit')

  expect(await screen.findByRole('tab', { name: 'Graph appearance' })).toBeInTheDocument()
  expect(screen.getByRole('tab', { name: 'Metrics selection' })).toBeInTheDocument()
  expect(container.querySelector('.graphing-graph-legend')).toBeNull()
})

test('a blocked source marks the metrics tab, from whichever tab is open', async () => {
  renderBody('edit', {
    issuesByRow: new Map([['A', [{ id: 'A', field: 'title', code: 'required' }]]])
  })
  await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))

  const metrics = screen.getByRole('tab', { name: 'Metrics selection' })

  expect(metrics.querySelector('.cmk-icon')).not.toBeNull()
  expect(
    screen.getByRole('tab', { name: 'Graph appearance' }).querySelector('.cmk-icon')
  ).toBeNull()
})

test('the metrics tab names a row by what the fetch resolved it to', async () => {
  const response = fetchDataResponse() as { data: Record<string, unknown> }
  vi.spyOn(client, 'POST').mockResolvedValue({
    ...response,
    data: {
      ...response.data,
      metrics: [metric('A', 'metric-a', 'CPU'), metric('Q', 'metric-q', 'CPU of my-host')],
      group_titles: [{ source_id: 'Q', title: 'util - <HOST_NAME>/<SERVICE_DESCRIPTION>' }]
    }
  } as never)
  renderBody('edit', { graph: graphObject([rrdSource('A'), rrdQuerySource('Q')]) })

  const metricsTab = await screen.findByRole('tabpanel')
  await waitFor(() => expect(within(metricsTab).getByText('CPU')).toBeInTheDocument())
  // Q fanned out to a single series, yet a group row is named by its group title.
  expect(
    within(metricsTab).getByTitle('util - <HOST_NAME>/<SERVICE_DESCRIPTION>')
  ).toBeInTheDocument()
  expect(within(metricsTab).queryByTitle('CPU of my-host')).not.toBeInTheDocument()
})

test('a row keeps the name of the last fetch until the one its edit triggers lands', async () => {
  const response = fetchDataResponse() as { data: Record<string, unknown> }
  vi.spyOn(client, 'POST').mockResolvedValue({
    ...response,
    data: {
      ...response.data,
      metrics: [metric('A', 'metric-a', 'CPU'), metric('Q', 'metric-q', 'CPU of my-host')],
      group_titles: [{ source_id: 'Q', title: 'util - <HOST_NAME>/<SERVICE_DESCRIPTION>' }]
    }
  } as never)
  const { props } = renderBody('edit', {
    graph: graphObject([rrdSource('A'), rrdQuerySource('Q')])
  })

  const metricsTab = await screen.findByRole('tabpanel')
  await waitFor(() =>
    expect(
      within(metricsTab).getByTitle('util - <HOST_NAME>/<SERVICE_DESCRIPTION>')
    ).toBeInTheDocument()
  )

  props.store.replace(fromApiDataSource(rrdSource('Q') as ApiDataSourceInput))
  await nextTick()

  expect(
    within(metricsTab).getByTitle('util - <HOST_NAME>/<SERVICE_DESCRIPTION>')
  ).toBeInTheDocument()
  expect(within(metricsTab).queryByTitle('CPU of my-host')).not.toBeInTheDocument()

  await waitFor(() => expect(within(metricsTab).getByTitle('CPU of my-host')).toBeInTheDocument())
})

test('the metrics tab carries no marker while nothing blocks the save', async () => {
  renderBody('edit')

  const metrics = await screen.findByRole('tab', { name: 'Metrics selection' })

  expect(metrics.querySelector('.cmk-icon')).toBeNull()
})

/**
 * Queries against whichever config tab is open. The inactive panel keeps its
 * `hidden` attribute, so role queries only ever see the open one.
 */
function configTab() {
  const panel = () => screen.getByRole('tabpanel')
  return {
    panel,
    toggles: () => within(panel()).getAllByRole('button', { name: 'Toggle details' }),
    open: (name: string) => userEvent.click(screen.getByRole('tab', { name }))
  }
}

test('a tab switch keeps one metrics row expanded and leaves its sibling alone', async () => {
  renderBody('edit')
  await screen.findByRole('tab', { name: 'Metrics selection' })
  const { toggles, open } = configTab()

  await fireEvent.click(toggles()[0]!)
  expect(toggles()[0]!).toHaveAttribute('aria-expanded', 'true')

  await open('Graph appearance')
  await open('Metrics selection')

  expect(toggles()[0]!).toHaveAttribute('aria-expanded', 'true')
  expect(toggles()[1]!).toHaveAttribute('aria-expanded', 'false')
})

test("a tab switch keeps the metrics table's selection", async () => {
  renderBody('edit')
  await screen.findByRole('tab', { name: 'Metrics selection' })
  const { panel, open } = configTab()

  const [selectA] = within(panel()).getAllByLabelText('Select row')
  await fireEvent.click(selectA!)
  expect(within(panel()).getByText('Selected rows: 1')).toBeInTheDocument()

  await open('Graph appearance')
  await open('Metrics selection')

  expect(within(panel()).getByText('Selected rows: 1')).toBeInTheDocument()
})

test("a tab switch keeps the appearance table's own collapse state", async () => {
  renderBody('edit', { graph: graphObject([rrdSource('A'), rrdQuerySource('B')]) })
  await screen.findByRole('tab', { name: 'Metrics selection' })
  const { toggles, open } = configTab()

  // Only the rrd_query row fans out into lines, and it starts open: collapse it.
  await open('Graph appearance')
  expect(toggles()).toHaveLength(1)
  await fireEvent.click(toggles()[0]!)
  expect(toggles()[0]!).toHaveAttribute('aria-expanded', 'false')

  await open('Metrics selection')
  await open('Graph appearance')

  expect(toggles()[0]!).toHaveAttribute('aria-expanded', 'false')
})

describe('settings slide-out', () => {
  test('is closed by default', () => {
    renderBody('edit')

    expect(screen.queryByRole('heading', { name: 'Custom graph settings' })).not.toBeInTheDocument()
  })

  test('opens when displaySettings is set, reflecting the current graph options', async () => {
    renderBody('edit', { displaySettings: true })

    expect(
      await screen.findByRole('heading', { name: 'Custom graph settings' })
    ).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Show zero values' })).toBeChecked()
  })

  test('accepting a change closes the panel and hands the edited options up', async () => {
    const { events } = renderBody('edit', { displaySettings: true })

    await fireEvent.click(await screen.findByRole('checkbox', { name: 'Show zero values' }))
    await fireEvent.click(screen.getByRole('button', { name: 'Accept' }))

    // DesignerBody's onSettingsUpdate closes the panel via the displaySettings v-model.
    expect(events['onUpdate:displaySettings'].mock.calls).toEqual([[false]])
    expect(events.onUpdateGraphOptions.mock.calls).toEqual([
      [expect.objectContaining({ omit_zero_metrics: true })]
    ])
  })

  test('cancelling discards the change instead of handing it up', async () => {
    const { events } = renderBody('edit', { displaySettings: true })

    await fireEvent.click(await screen.findByRole('checkbox', { name: 'Show zero values' }))
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(events['onUpdate:displaySettings'].mock.calls).toEqual([[false]])
    expect(events.onUpdateGraphOptions).not.toHaveBeenCalled()
  })
})

test('states a failed preview fetch over the preview, offering a retry', async () => {
  const postSpy = vi.spyOn(client, 'POST')
  postSpy.mockRejectedValue(new Error('crash'))
  renderBody('view')

  expect(await screen.findByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(screen.getByText('crash')).toBeInTheDocument()

  postSpy.mockResolvedValue(fetchDataResponse())
  await fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

  await waitFor(() =>
    expect(screen.queryByText('Graph data could not be loaded.')).not.toBeInTheDocument()
  )
  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
})

test("states the response's own per-metric errors without offering a retry", async () => {
  const response = fetchDataResponse() as { data: Record<string, unknown> }
  vi.spyOn(client, 'POST').mockResolvedValue({
    ...response,
    data: { ...response.data, errors: ['The data backend is not reachable.'] }
  } as never)
  renderBody('view')

  expect(await screen.findByText('The data backend is not reachable.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
})

test("states the response's own warnings over the preview it drew anyway", async () => {
  const response = fetchDataResponse() as { data: Record<string, unknown> }
  vi.spyOn(client, 'POST').mockResolvedValue({
    ...response,
    data: { ...response.data, warnings: ['The query for A matched more than 100 time series.'] }
  } as never)
  renderBody('view')

  const message = await screen.findByText('The query for A matched more than 100 time series.')
  expect(message.closest('.cmk-surface-notice')).toHaveClass('cmk-surface-notice--warning')
  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
})

function builtGraphResponse(): unknown {
  const response = fetchDataResponse() as { data: Record<string, unknown> }
  return { ...response, data: { ...response.data, internal: 'built-graph' } }
}

test('an embedded preview takes no input', async () => {
  renderBody('edit', { isEmbedded: true })

  expect((await screen.findByTestId('time-series-graph')).closest('[inert]')).not.toBeNull()
})

test('an embedded preview has no header above the graph', async () => {
  renderBody('edit', { isEmbedded: true })
  await screen.findByTestId('time-series-graph')

  expect(screen.queryByText('My graph')).not.toBeInTheDocument()
  expect(
    screen.queryByRole('group', { name: 'Graph zoom controls and action menu' })
  ).not.toBeInTheDocument()
})

test('an edit-mode preview shows its header above the graph', async () => {
  renderBody('edit')
  await screen.findByTestId('time-series-graph')

  expect(screen.getByText('My graph')).toBeInTheDocument()
  expect(
    screen.getByRole('group', { name: 'Graph zoom controls and action menu' })
  ).toBeInTheDocument()
})

test('an edit-mode preview shows no burger menu', async () => {
  vi.spyOn(client, 'POST').mockResolvedValue(builtGraphResponse() as never)

  renderBody('edit')

  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Action menu' })).not.toBeInTheDocument()
})

test('states an empty custom graph over a drawn frame', async () => {
  renderBody('view', { graph: graphObject([]) })

  expect(await screen.findByText('No metrics added')).toBeInTheDocument()
  expect(screen.getByText('Add a source to visualize your data')).toBeInTheDocument()
  // The frame is drawn even with nothing to plot, so the notice has a graph to sit over.
  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
  // An empty graph is not a failure: nothing to retry.
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
})

test('says nothing about emptiness once a source has been added', async () => {
  renderBody('view')

  expect(await screen.findByTestId('time-series-graph')).toBeInTheDocument()
  expect(screen.queryByText('No metrics added')).not.toBeInTheDocument()
})

test.each(['view', 'edit'] as const)('the %s-mode preview arms the pan gesture', async (mode) => {
  renderBody(mode)

  expect(await screen.findByTestId('pan-enabled')).toHaveTextContent('true')
})

test('a given time range keeps the preview off the page time picker', async () => {
  useGlobalTimeRange().setActiveTimeRange(PAST_WINDOW, 'time_picker')
  const postSpy = echoingPostSpy()
  const timeRange = { start: 1_700_000_000 - 4 * 3600, end: 1_700_000_000 }
  const harness = defineComponent({
    setup() {
      useProvideFilterDefinitions({ definitions: filterDefinitions, groups: {} })
      return () => h(DesignerBody, { ...bodyProps(), timeRange })
    }
  })
  render(harness)

  await waitFor(() => expect(postSpy).toHaveBeenCalled())
  expect(requestedRangeOf(postSpy.mock.calls[0]!)).toMatchObject(timeRange)
})

test('a new time range replaces a zoom on the preview, so a reset returns to the new range', async () => {
  const postSpy = echoingPostSpy()
  const lastFourHours = { start: 1_700_000_000 - 4 * 3600, end: 1_700_000_000 }
  const lastHour = { start: 1_700_000_000 - 3600, end: 1_700_000_000 }
  const timeRange = ref(lastFourHours)
  const harness = defineComponent({
    setup() {
      useProvideFilterDefinitions({ definitions: filterDefinitions, groups: {} })
      return () => h(DesignerBody, { ...bodyProps(), timeRange: timeRange.value })
    }
  })
  render(harness)
  const lastRequested = () => requestedRangeOf(postSpy.mock.calls.at(-1)!)
  await waitFor(() => expect(postSpy).toHaveBeenCalled())

  await fireEvent.click(await screen.findByTestId('pan-back'))
  await waitFor(
    () => expect(lastRequested()).toMatchObject({ start: lastFourHours.start - PAN_SECONDS }),
    { timeout: PAN_REFETCH_TIMEOUT_MS }
  )
  timeRange.value = lastHour
  await waitFor(() => expect(lastRequested()).toMatchObject(lastHour))
  await fireEvent.click(screen.getByTestId('pan-back'))
  await waitFor(
    () => expect(lastRequested()).toMatchObject({ start: lastHour.start - PAN_SECONDS }),
    { timeout: PAN_REFETCH_TIMEOUT_MS }
  )
  await fireEvent.click(screen.getByTestId('reset'))

  await waitFor(() => expect(lastRequested()).toMatchObject(lastHour), {
    timeout: PAN_REFETCH_TIMEOUT_MS
  })
})

test('the same time range in a new object leaves a zoom on the preview in place', async () => {
  const postSpy = echoingPostSpy()
  const lastFourHours = { start: 1_700_000_000 - 4 * 3600, end: 1_700_000_000 }
  const timeRange = ref(lastFourHours)
  const harness = defineComponent({
    setup() {
      useProvideFilterDefinitions({ definitions: filterDefinitions, groups: {} })
      return () => h(DesignerBody, { ...bodyProps(), timeRange: timeRange.value })
    }
  })
  render(harness)
  const lastRequested = () => requestedRangeOf(postSpy.mock.calls.at(-1)!)
  await waitFor(() => expect(postSpy).toHaveBeenCalled())
  await fireEvent.click(await screen.findByTestId('pan-back'))
  await waitFor(
    () => expect(lastRequested()).toMatchObject({ start: lastFourHours.start - PAN_SECONDS }),
    { timeout: PAN_REFETCH_TIMEOUT_MS }
  )

  timeRange.value = { ...lastFourHours }
  await nextTick()
  await fireEvent.click(screen.getByTestId('reset'))

  await waitFor(() => expect(lastRequested()).toMatchObject(lastFourHours), {
    timeout: PAN_REFETCH_TIMEOUT_MS
  })
})

test('a pan on the preview refetches the shifted window, keeping its span', async () => {
  const postSpy = echoingPostSpy()
  renderBody('edit')

  await waitFor(() => expect(postSpy).toHaveBeenCalled())
  const before = requestedRangeOf(postSpy.mock.calls[0]!)

  await fireEvent.click(await screen.findByTestId('pan-back'))

  await waitFor(
    () => {
      const latest = requestedRangeOf(postSpy.mock.calls.at(-1)!)
      expect(latest).toEqual({
        start: before.start - PAN_SECONDS,
        end: before.end - PAN_SECONDS,
        step: before.step
      })
    },
    { timeout: PAN_REFETCH_TIMEOUT_MS }
  )
})

test('a pan in view mode moves the window but leaves the context view where it was', async () => {
  useGlobalTimeRange().setActiveTimeRange(PAST_WINDOW, 'time_picker')
  const postSpy = echoingPostSpy()
  renderBody('view')

  await waitFor(() => expect(postSpy.mock.calls).toHaveLength(2))
  const mainBefore = requestedRangeOf(postSpy.mock.calls[0]!)

  await fireEvent.click(await screen.findByTestId('pan-back'))

  await waitFor(() => expect(postSpy.mock.calls).toHaveLength(3), {
    timeout: PAN_REFETCH_TIMEOUT_MS
  })
  expect(requestedRangeOf(postSpy.mock.calls[2]!)).toEqual({
    start: mainBefore.start - PAN_SECONDS,
    end: mainBefore.end - PAN_SECONDS,
    step: mainBefore.step
  })
  // Only the main window was asked for again: the strip stayed where it was.
  expect(postSpy.mock.calls).toHaveLength(3)
})

/** A fetch response in which `sourceId` fanned out into one series per entry of `titles`. */
function fanOutResponse(sourceId: string, titles: string[]): unknown {
  return {
    data: {
      time_range: { start: 0, end: 3600, step: 60 },
      metrics: titles.map((title, index) => metric(sourceId, `metric-${index}`, title)),
      group_titles: [],
      horizontal_lines: [],
      warnings: [],
      errors: []
    },
    error: undefined,
    response: new Response(null, { status: 200 })
  }
}

function drawnTitles(): string {
  return screen.getByTestId('drawn').textContent!
}

function lastPostedSources(postSpy: ReturnType<typeof vi.spyOn>): ApiDataSource[] {
  const calls = postSpy.mock.calls
  const options = calls[calls.length - 1]![1] as {
    body: { content: { data_sources: ApiDataSource[] } }
  }
  return options.body.content.data_sources
}

test('toggling visibility in the appearance table drops the metric from the preview and back', async () => {
  renderBody('edit')
  await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))
  const chart = screen.getByTestId('time-series-graph')
  await waitFor(() => expect(chart).toHaveTextContent('CPU'))

  const [hideA] = within(screen.getByRole('tabpanel')).getAllByRole('button', {
    name: 'Toggle visibility'
  })
  await fireEvent.click(hideA!)

  await waitFor(() => expect(chart).not.toHaveTextContent('CPU'))
  expect(chart).toHaveTextContent('Memory')

  await fireEvent.click(hideA!)
  await waitFor(() => expect(chart).toHaveTextContent('CPU'))
})

test.each([
  { kind: 'an RRD query', source: () => rrdQuerySource('Q'), telemetryMetricsAvailable: false },
  {
    kind: 'an OpenTelemetry metrics query',
    source: () => telemetryMetricsSource('Q'),
    telemetryMetricsAvailable: true
  }
])(
  'hiding the parent of $kind takes every nested line off the preview at once',
  async ({ source, telemetryMetricsAvailable }) => {
    vi.spyOn(client, 'POST').mockResolvedValue(
      fanOutResponse('Q', ['host-1', 'host-2', 'host-3']) as never
    )
    renderBody('edit', {
      graph: graphObject([source()]),
      telemetryMetricsAvailable
    })
    await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))
    await waitFor(() => expect(drawnTitles()).toBe('host-1,host-2,host-3'))

    // Nested lines carry no toggle of their own.
    const panel = screen.getByRole('tabpanel')
    const parentToggles = within(panel).getAllByRole('button', { name: 'Toggle visibility' })
    expect(parentToggles).toHaveLength(1)

    await fireEvent.click(parentToggles[0]!)

    await waitFor(() => expect(drawnTitles()).toBe(''))
  }
)

test('changing a line style sends the new representation with the next preview fetch', async () => {
  const postSpy = vi.spyOn(client, 'POST').mockResolvedValue(fetchDataResponse() as never)
  renderBody('edit', { graph: graphObject([rrdSource('A')]) })
  await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))
  await waitFor(() => expect(postSpy).toHaveBeenCalled())
  expect(lastPostedSources(postSpy)[0]!.line_type).toBe('line')

  for (const { label, lineType } of [
    { label: 'Area', lineType: 'area' },
    { label: 'Stack', lineType: 'stack' }
  ]) {
    await fireEvent.click(screen.getByRole('combobox', { name: 'Line style' }))
    await fireEvent.click(await screen.findByRole('option', { name: label }))

    await waitFor(() => expect(lastPostedSources(postSpy)[0]!.line_type).toBe(lineType), {
      timeout: PAN_REFETCH_TIMEOUT_MS
    })
  }
})

test('a multi-selection query is one row to configure and one line per matching series', async () => {
  vi.spyOn(client, 'POST').mockResolvedValue(
    fanOutResponse('Q', ['host-1', 'host-2', 'host-3']) as never
  )
  renderBody('edit', { graph: graphObject([rrdQuerySource('Q')]) })
  await screen.findByRole('tab', { name: 'Metrics selection' })

  expect(within(screen.getByRole('tabpanel')).getAllByLabelText('Select row')).toHaveLength(1)

  await userEvent.click(screen.getByRole('tab', { name: 'Graph appearance' }))
  await waitFor(() => expect(drawnTitles()).toBe('host-1,host-2,host-3'))
})

test('hovering a source row in the metrics tab highlights the lines it resolved to', async () => {
  renderBody('edit')

  await waitFor(() => expect(screen.getByTestId('drawn')).toHaveTextContent('CPU'))
  expect(screen.getByTestId('highlighted').textContent).toBe('')

  const rowA = screen.getAllByRole('checkbox', { name: 'Select row' })[0]!.closest('tr')!
  await fireEvent.mouseEnter(rowA)
  expect(screen.getByTestId('highlighted')).toHaveTextContent('metric-a')

  await fireEvent.mouseLeave(rowA)
  expect(screen.getByTestId('highlighted').textContent).toBe('')
})

test('switching mode drops a highlight the unmounted legend left behind', async () => {
  const { setMode } = renderBody('view')

  await waitFor(() => expect(screen.getByTestId('drawn')).toHaveTextContent('CPU'))
  await fireEvent.mouseEnter(screen.getByText('CPU').closest('tr')!)
  expect(screen.getByTestId('highlighted')).toHaveTextContent('metric-a')

  setMode('edit')

  await waitFor(() => expect(screen.getByTestId('highlighted').textContent).toBe(''))
})

test('the edit action on a calculation row opens the slideout on that calculation', async () => {
  renderBody('edit', {
    graph: graphObject([
      rrdSource('A'),
      rrdSource('B'),
      formulaSource('C', {
        op: 'difference',
        operands: [
          { op: 'ref', id: 'A' },
          { op: 'ref', id: 'B' }
        ]
      })
    ])
  })
  await screen.findByRole('tab', { name: 'Metrics selection' })

  await fireEvent.click(screen.getByRole('button', { name: 'Edit calculation' }))

  expect(await screen.findByRole('button', { name: 'Calculate & update' })).toBeInTheDocument()
  expect(screen.getByLabelText('Formula input')).toHaveValue('A - B')
})

function calculationGraph(): CustomGraphObject {
  return graphObject([
    rrdSource('A'),
    rrdSource('B'),
    formulaSource('C', {
      op: 'difference',
      operands: [
        { op: 'ref', id: 'A' },
        { op: 'ref', id: 'B' }
      ]
    })
  ])
}

async function deleteCalculationC(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(await screen.findByRole('button', { name: 'Delete C' }))
  const confirmation = await screen.findByRole('dialog', { name: /Delete metric/ })
  await user.click(within(confirmation).getByRole('button', { name: 'Delete' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Delete C' })).toBeNull())
}

test('closing the slideout after deleting the calculation focuses "Add calculation"', async () => {
  const user = userEvent.setup()
  renderBody('edit', { graph: calculationGraph() })
  await screen.findByRole('tab', { name: 'Metrics selection' })

  await user.click(screen.getByRole('button', { name: 'Edit calculation' }))
  await deleteCalculationC(user)
  await user.click(screen.getByRole('button', { name: 'Preview in graph' }))

  await waitFor(() => expect(screen.getByRole('button', { name: 'Add calculation' })).toHaveFocus())
})

describe('with the calculation inline', () => {
  test('adding a calculation replaces the tabs until going back', async () => {
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })

    await fireEvent.click(screen.getByRole('button', { name: 'Add calculation' }))

    expect(await screen.findByRole('button', { name: 'Calculate & add' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Metrics selection' })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    await fireEvent.click(screen.getByRole('button', { name: 'Back to metrics selection' }))

    expect(await screen.findByRole('tab', { name: 'Metrics selection' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Calculate & add' })).not.toBeInTheDocument()
  })

  test('the edit action on a calculation row opens that calculation', async () => {
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })

    await fireEvent.click(screen.getByRole('button', { name: 'Edit calculation' }))

    expect(await screen.findByRole('button', { name: 'Calculate & update' })).toBeInTheDocument()
    expect(screen.getByLabelText('Formula input')).toHaveValue('A - B')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  test('a calculation added in the view shows in the table after going back', async () => {
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })
    await fireEvent.click(screen.getByRole('button', { name: 'Add calculation' }))

    await fireEvent.update(await screen.findByLabelText('Formula input'), 'A + B')
    await fireEvent.click(screen.getByRole('button', { name: 'Calculate & add' }))
    await fireEvent.click(screen.getByRole('button', { name: 'Back to metrics selection' }))

    expect(await screen.findByRole('cell', { name: 'D' })).toBeInTheDocument()
  })

  test('the row selection survives a visit to the calculation', async () => {
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })
    await fireEvent.click(screen.getAllByRole('checkbox', { name: 'Select row' })[0]!)

    await fireEvent.click(screen.getByRole('button', { name: 'Add calculation' }))
    await fireEvent.click(await screen.findByRole('button', { name: 'Back to metrics selection' }))

    expect(screen.getAllByRole('checkbox', { name: 'Select row' })[0]!).toBeChecked()
  })

  test('going back focuses the action that opened the calculation', async () => {
    const user = userEvent.setup()
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })

    await user.click(screen.getByRole('button', { name: 'Edit calculation' }))
    await user.click(await screen.findByRole('button', { name: 'Back to metrics selection' }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Edit calculation' })).toHaveFocus()
    )
  })

  test('going back after deleting the calculation focuses "Add calculation"', async () => {
    const user = userEvent.setup()
    renderBody('edit', { calculationPlacement: 'inline', graph: calculationGraph() })
    await screen.findByRole('tab', { name: 'Metrics selection' })

    await user.click(screen.getByRole('button', { name: 'Edit calculation' }))
    await deleteCalculationC(user)
    await user.click(screen.getByRole('button', { name: 'Back to metrics selection' }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Add calculation' })).toHaveFocus()
    )
  })

  test('opening a transformation focuses its metric selection', async () => {
    renderBody('edit', {
      calculationPlacement: 'inline',
      graph: graphObject([
        rrdSource('A'),
        formulaSource('C', { op: 'percentile', percentile: 95, operand: { op: 'ref', id: 'A' } })
      ])
    })
    await screen.findByRole('tab', { name: 'Metrics selection' })

    await fireEvent.click(screen.getByRole('button', { name: 'Edit calculation' }))

    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Metric' })).toHaveFocus())
  })
})

test('hiding the first source re-labels the table in the unit the preview axis moves to', async () => {
  echoingPostSpy(
    fetchDataResponse([
      metric('A', 'metric-a', 'CPU', [1, 2], siUnit('B')),
      metric('B', 'metric-b', 'Memory', [1, 2], siUnit('W'))
    ])
  )
  renderBody('edit')
  await userEvent.click(await screen.findByRole('tab', { name: 'Graph appearance' }))
  const table = screen.getByRole('tabpanel')
  await waitFor(() => expect(drawnTitles()).toBe('CPU,Memory'))
  // With no unit configured the axis takes the first drawn metric's, and the table follows it.
  expect(screen.getByTestId('axis-unit').textContent).toBe('B')
  expect(statsOfRow('Memory', table)).toEqual(['1 B', '1.5 B', '2 B', '2 B'])

  const [hideCpu] = within(table).getAllByRole('button', { name: 'Toggle visibility' })
  await fireEvent.click(hideCpu!)

  await waitFor(() => expect(screen.getByTestId('axis-unit').textContent).toBe('W'))
  expect(statsOfRow('Memory', table)).toEqual(['1 W', '1.5 W', '2 W', '2 W'])
})
