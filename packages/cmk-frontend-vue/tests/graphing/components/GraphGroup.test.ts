/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { CalendarDateTime, type ZonedDateTime, toZoned } from '@internationalized/date'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/vue'
import type { CmkTimeSeriesGraph } from 'cmk-shared-typing/typescript/cmk_time_series_graph'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import type { DateTimeRange } from 'cmk-ui-library/components/date-time'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import {
  FakeResizeObserver,
  deliverSize,
  deliverSizes,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { nextTick } from 'vue'

import {
  resetGlobalTimeState,
  useGlobalRefresh,
  useGlobalTimeRange
} from '@/graphing/GlobalTimePicker/globalTimeState'
import GraphGroup from '@/graphing/components/GraphGroup.vue'
import { MAX_FIGURE_WIDTH } from '@/graphing/components/constants'
import type { GraphDisplayOptions } from '@/graphing/types'

import { FakeIntersectionObserver, reportIntersection } from '@tests/lib/fakeIntersectionObserver'

// Hoisted so the panel stub below can bake the ranges its buttons report into its template.
const { RANGE_START, RANGE_END, PAN_TARGET, ZOOM_TARGET } = vi.hoisted(() => {
  // Inside the navigable time axis, which starts in 2008: a range before it would hold the
  // brush strip against its near end rather than centring it on the window.
  const start = 1_700_000_000
  const end = start + 1_000
  return {
    RANGE_START: start,
    RANGE_END: end,
    PAN_TARGET: { start: start + 500, end: end + 500 },
    ZOOM_TARGET: { start: start + 100, end: start + 200 }
  }
})

// Stub keeps the test independent of the panel's rendering; the buttons simulate local
// time range interactions reported back to the group: "pan" keeps the span,
// "zoom" changes it. "mark" stands in for the state a panel holds itself, e.g. its zoom session.
vi.mock('@/graphing/components/GraphPanel.vue', async () => {
  const { ref } = await import('vue')
  return {
    default: {
      setup() {
        return { marked: ref(false) }
      },
      props: [
        'metrics',
        'dataTimeRange',
        'requestedTimeRange',
        'title',
        'figureWidth',
        'consolidationFn',
        'brushSnapshot',
        'yAxis',
        'showTitle',
        'showTimestamp',
        'showValueAxis',
        'showTimeAxis',
        'minValueAxisWidth',
        'shadedRegions'
      ],
      emits: ['update:requestedTimeRange', 'update:consolidationFn', 'inspect'],
      template: `<div
      data-testid="graph-panel"
      :data-figure-width="figureWidth"
      :data-show-title="showTitle"
      :data-show-timestamp="showTimestamp"
      :data-show-value-axis="showValueAxis"
      :data-show-time-axis="showTimeAxis"
      :data-min-value-axis-width="minValueAxisWidth"
    >
      <span>{{ title }}</span>
      <!-- The real panel renders the host's notice over its plot; the mock must too. -->
      <slot name="notice" />
      <span data-testid="brush-geometry">{{ brushSnapshot
        ? brushSnapshot.drawnDomain.start + ',' + brushSnapshot.drawnDomain.end + '|' +
          brushSnapshot.window.start + ',' + brushSnapshot.window.end
        : 'none' }}</span>
      <span data-testid="panel-y-axis-range">{{ yAxis?.vertical_range?.max ?? 'none' }}</span>
      <span data-testid="panel-shaded-regions">{{ shadedRegions?.length ?? 'none' }}</span>
      <span data-testid="panel-consolidation">{{ consolidationFn }}</span>
      <button @click="$emit('update:consolidationFn', 'min')">consolidate by min</button>
      <button @click="$emit('update:consolidationFn', 'avg')">consolidate by avg</button>
      <button @click="$emit('update:requestedTimeRange', { start: ${PAN_TARGET.start}, end: ${PAN_TARGET.end} }, 'translated_timerange')">
        pan
      </button>
      <button @click="$emit('update:requestedTimeRange', { start: ${ZOOM_TARGET.start}, end: ${ZOOM_TARGET.end} }, 'changed_timerange_span')">
        zoom
      </button>
      <button @click="$emit('inspect')">inspect</button>
      <button @click="marked = true">mark</button>
      <span data-testid="panel-marked">{{ marked }}</span>
    </div>`
    }
  }
})

const TZ = 'Europe/Berlin'
const zoned = (day: number): ZonedDateTime =>
  toZoned(new CalendarDateTime(2026, 3, day, 0, 0), TZ, 'compatible')
const range = (fromDay: number, toDay: number): DateTimeRange => ({
  from: zoned(fromDay),
  to: zoned(toDay)
})
const epochSeconds = (value: ZonedDateTime): number => Math.floor(value.toDate().getTime() / 1000)

const UNIT: components['schemas']['ApiUnitFormat'] = {
  notation: 'decimal',
  symbol: '',
  precision: { type: 'auto', digits: 2 },
  convertible: true
}

function makeGraphDefinition(title: string): CmkTimeSeriesGraph {
  return {
    size: { width: 70, height: 16, mode: 'fixed' },
    options: {
      header: { title, show_graph_time: true },
      name: title.toLowerCase(),
      x_axis: null,
      y_axis: null,
      font_size_pt: 8
    },
    interaction: {
      brush: 'enabled',
      burger: 'enabled',
      zoom: 'enabled',
      panning: 'enabled',
      hover: 'enabled',
      pin: 'enabled'
    },
    internal: JSON.stringify({ graphs: [], title })
  }
}

const FETCHED = {
  metrics: [
    {
      metadata: { name: 'cpu', title: 'CPU', unit: UNIT, color: '#ff0000' },
      render: { shape: 'area', stack: 'area', inverse: false },
      data_points: [1, 2, 3]
    }
  ],
  time_range: { start: RANGE_START, end: RANGE_END, step: 60 },
  horizontal_lines: [],
  shaded_regions: [
    {
      name: 'region-0',
      title: 'OK area',
      color: '#15d1a0',
      data_points: { lower: [1], upper: [2] }
    }
  ],
  warnings: [],
  errors: []
}

// A failure as the REST layer really delivers one, so it travels `unwrap`'s own error path rather
// than arriving as a hand-thrown Error: only that path decides what of a response reaches the user.
const apiFailure = (status: number, title: string, detail: string) => ({
  data: undefined,
  error: { title, detail },
  response: new Response(JSON.stringify({ title, detail }), { status })
})

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let postSpy: any

const requestedRanges = (): { start: number; end: number; step: number }[] =>
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  postSpy.mock.calls.map((call: any) => call[1].body.requested_time_range)

const requestedGraphTitles = (): string[] =>
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  postSpy.mock.calls.map((call: any) => JSON.parse(call[1].body.internal).title)

const requestedConsolidationsByGraphTitle = (): string[] =>
  postSpy.mock.calls.map(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (call: any) =>
      `${JSON.parse(call[1].body.internal).title}: ${call[1].body.consolidation_function}`
  )

// GraphGroup runs useGraphData twice - once for the graphs, once for the brush overviews beneath
// them - so fetching one panel with the brush enabled issues this many requests.
const REQUESTS_PER_PANEL = 2

// A full-width group (no figure_width) derives its width from #main_page_content. jsdom reports
// zero-sized rects, so we mock rect sizes here to enable the fetch guard (so GraphPanel elements
// render at all) and to assert proper calculation of the graphs' effective width.
const MAIN_PAGE_CONTENT_ID = 'main_page_content'
// Inside a view widget's iframe there is no #main_page_content; the group sizes to this instead.
const DASHLET_CONTENT_WRAPPER_ID = 'dashlet_content_wrapper'
const PANEL_PADDING_STYLE_ID = 'panel-padding'
let containerRight = 1_000
let groupLeft = 0

const domRect = (left: number, right: number): DOMRect => ({
  x: left,
  y: 0,
  left,
  right,
  top: 0,
  bottom: 0,
  width: right - left,
  height: 0,
  toJSON: () => ({})
})

beforeEach(() => {
  containerRight = 1_000
  groupLeft = 0

  const mainPageContent = document.createElement('div')
  mainPageContent.id = MAIN_PAGE_CONTENT_ID
  document.body.appendChild(mainPageContent)

  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: Element
  ): DOMRect {
    if (this.id === MAIN_PAGE_CONTENT_ID || this.id === DASHLET_CONTENT_WRAPPER_ID) {
      return domRect(0, containerRight)
    }
    if (this.classList.contains('graphing-graph-group')) {
      return domRect(groupLeft, containerRight)
    }
    return domRect(0, 0)
  })

  useGlobalTimeRange().setActiveTimeRange(null, 'time_picker')
  postSpy = vi.spyOn(client, 'POST')
  postSpy.mockResolvedValue({
    data: FETCHED,
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
})

afterEach(() => {
  document.getElementById(MAIN_PAGE_CONTENT_ID)?.remove()
  document.getElementById(PANEL_PADDING_STYLE_ID)?.remove()
  resetGlobalTimeState()
  vi.useRealTimers()
})

const skeletons = (): NodeListOf<Element> => document.querySelectorAll('.graphing-graph-skeleton')

const panels = (): NodeListOf<Element> => document.querySelectorAll('[data-testid="graph-panel"]')

const group = (): Element | null => document.querySelector('.graphing-graph-group')

// Scoped deliberately: the group's live region carries the same message as the pill, so an
// unscoped text query matches twice.
const notice = (): HTMLElement | null => document.querySelector('.cmk-surface-notice')
const notices = (): NodeListOf<Element> => document.querySelectorAll('.cmk-surface-notice')

const EVERYTHING_SHOWN: GraphDisplayOptions = {
  show_consolidation: true,
  show_legend: true,
  show_title: true,
  show_vertical_axis: true,
  show_time_axis: true
}

// As the legacy pages do to put each graph on its own padded box.
function padPanels(padding: string): void {
  const style = document.createElement('style')
  style.id = PANEL_PADDING_STYLE_ID
  style.textContent = `.graphing-graph-group { --graphing-graph-group-panel-padding: ${padding}; }`
  document.head.appendChild(style)
}

function renderGroup(
  graphs: CmkTimeSeriesGraph[] = [makeGraphDefinition('CPU utilization')],
  displayOptions: Partial<GraphDisplayOptions> | null = null
) {
  return render(GraphGroup, {
    props: {
      initial_time_range_start: RANGE_START,
      initial_time_range_end: RANGE_END,
      graphs,
      ...(displayOptions === null ? {} : { display: { ...EVERYTHING_SHOWN, ...displayOptions } })
    }
  })
}

test('shows one skeleton per graph definition from the first moment', async () => {
  vi.useFakeTimers()
  postSpy.mockReturnValue(new Promise(() => {}))
  renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])

  // A first load has no curves to leave up, so its wait is skeletonised without the delay a
  // refetch is held back by.
  await nextTick()
  expect(skeletons()).toHaveLength(2)
  expect(group()).toHaveAttribute('aria-busy', 'true')
  // No panel has been rendered to measure, so the skeleton keeps its own estimate.
  expect((skeletons()[0] as HTMLElement).style.height).toBe('')
  // The skeletons are aria-hidden; the announcement comes from the group's live region.
  expect(screen.getByRole('status')).toBeInTheDocument()
})

test('covers the panels with skeletons once a refetch outlasts the delay', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  expect(panels()).toHaveLength(1)

  postSpy.mockReturnValue(new Promise(() => {}))
  await fireEvent.click(screen.getByText('pan'))
  await vi.advanceTimersByTimeAsync(1_000)

  expect(panels()).toHaveLength(1)
  expect(panels()[0]).not.toBeVisible()
  expect(skeletons()).toHaveLength(1)
})

test('a panel keeps what it holds through a refetch that outlasts the delay', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  await fireEvent.click(screen.getByText('mark'))

  let land!: (response: unknown) => void
  postSpy.mockReturnValue(
    new Promise((resolve) => {
      land = resolve
    })
  )
  await fireEvent.click(screen.getByText('pan'))
  await vi.advanceTimersByTimeAsync(1_000)
  expect(skeletons()).toHaveLength(1)

  land({ data: FETCHED, error: undefined, response: new Response('{}', { status: 200 }) })
  await vi.advanceTimersByTimeAsync(0)

  expect(skeletons()).toHaveLength(0)
  expect(screen.getByTestId('panel-marked')).toHaveTextContent('true')
})

test('reports the busy state from the first moment of a refetch too', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)

  postSpy.mockReturnValue(new Promise(() => {}))
  await fireEvent.click(screen.getByText('pan'))
  await nextTick()

  expect(group()).toHaveAttribute('aria-busy', 'true')
  expect(panels()).toHaveLength(1)
  expect(skeletons()).toHaveLength(0)
})

test('a fast refetch swaps straight to the new panels without a skeleton', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  expect(panels()).toHaveLength(1)

  await fireEvent.click(screen.getByText('pan'))
  await vi.advanceTimersByTimeAsync(999)

  // The assertions below would hold just as well had the pan never fetched at all.
  expect(requestedRanges()).toContainEqual({ ...PAN_TARGET, step: 60 })
  expect(skeletons()).toHaveLength(0)
  expect(panels()).toHaveLength(1)
  expect(group()).toHaveAttribute('aria-busy', 'false')
})

test('a refetch failing after its skeletons are up replaces them with the error', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  expect(panels()).toHaveLength(1)

  let fail!: (reason: Error) => void
  postSpy.mockReturnValue(
    new Promise((_resolve, reject) => {
      fail = reject
    })
  )
  await fireEvent.click(screen.getByText('pan'))
  await vi.advanceTimersByTimeAsync(1_000)
  expect(skeletons()).toHaveLength(1)

  fail(new Error('gone'))
  await vi.advanceTimersByTimeAsync(0)

  // A failed refetch keeps the previous data, so the notice lands over its panel.
  expect(skeletons()).toHaveLength(0)
  expect(panels()).toHaveLength(1)
  expect(within(notice()!).getByText('gone')).toBeInTheDocument()
})

// The shape an unpopulated RRD resolves to: the metric is returned, every point is null.
const FETCHED_WITHOUT_DATA = {
  ...FETCHED,
  metrics: [{ ...FETCHED.metrics[0], data_points: [null, null, null] }],
  shaded_regions: []
}

const resolvesWith = (payload: unknown) =>
  postSpy.mockResolvedValue({
    data: payload,
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)

test('a panel whose points are all null states that there is no data', async () => {
  vi.useFakeTimers()
  resolvesWith(FETCHED_WITHOUT_DATA)

  renderGroup()
  await vi.advanceTimersByTimeAsync(0)

  expect(panels()).toHaveLength(1)
  expect(within(notice()!).getByText('No data available')).toBeInTheDocument()
})

test('states a panel notice inside the panel it describes', async () => {
  vi.useFakeTimers()
  resolvesWith(FETCHED_WITHOUT_DATA)

  renderGroup()
  await vi.advanceTimersByTimeAsync(0)

  // Over the plot rather than beside it: a sibling would centre on the brush and legend too.
  expect(panels()[0]!.contains(notice())).toBe(true)
})

test('a first load that failed has no panel, so its notice stands alone', async () => {
  vi.useFakeTimers()
  postSpy.mockRejectedValue(new Error('gone'))

  renderGroup()
  await vi.advanceTimersByTimeAsync(1_000)

  expect(panels()).toHaveLength(0)
  expect(within(notice()!).getByText('gone')).toBeInTheDocument()
})

test('retrying from a panel notice refetches', async () => {
  vi.useFakeTimers()
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  postSpy.mockRejectedValue(new Error('gone'))
  await fireEvent.click(screen.getByText('pan'))
  await vi.advanceTimersByTimeAsync(1_000)
  const before = postSpy.mock.calls.length

  resolvesWith(FETCHED)
  await fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await vi.advanceTimersByTimeAsync(0)

  expect(postSpy.mock.calls.length).toBeGreaterThan(before)
})

test('a fetch failure over an empty panel states the failure alone', async () => {
  vi.useFakeTimers()
  resolvesWith(FETCHED_WITHOUT_DATA)
  renderGroup()
  await vi.advanceTimersByTimeAsync(0)
  expect(within(notice()!).getByText('No data available')).toBeInTheDocument()

  let fail!: (reason: Error) => void
  postSpy.mockReturnValue(
    new Promise((_resolve, reject) => {
      fail = reject
    })
  )
  await fireEvent.click(screen.getByText('pan'))
  fail(new Error('gone'))
  await vi.advanceTimersByTimeAsync(1_000)

  // One pill, not the failure stacked on top of the emptiness it superseded.
  expect(notices()).toHaveLength(1)
  expect(screen.queryByText('No data available')).not.toBeInTheDocument()
})

test('an error arriving after the skeletons are up replaces them', async () => {
  vi.useFakeTimers()
  let fail!: (reason: Error) => void
  postSpy.mockReturnValue(
    new Promise((_resolve, reject) => {
      fail = reject
    })
  )
  renderGroup()
  // A full-width group fetches only after onMounted measures the page
  await nextTick()

  vi.advanceTimersByTime(1_000)
  await nextTick()
  expect(skeletons()).toHaveLength(1)

  fail(new Error('crash'))
  await vi.advanceTimersByTimeAsync(0)

  expect(skeletons()).toHaveLength(0)
  expect(within(notice()!).getByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(within(notice()!).getByText('crash')).toBeInTheDocument()
  expect(group()).toHaveAttribute('aria-busy', 'false')
})

test("a load's skeletons give way to the panels as its data arrives", async () => {
  vi.useFakeTimers()
  renderGroup()

  // Flush the already-resolved fetch without reaching the one-second threshold.
  await vi.advanceTimersByTimeAsync(999)
  expect(panels()).toHaveLength(1)
  expect(skeletons()).toHaveLength(0)
  expect(group()).toHaveAttribute('aria-busy', 'false')

  // The pending delay must have been cancelled, not merely outrun by the data.
  await vi.advanceTimersByTimeAsync(1_000)
  expect(skeletons()).toHaveLength(0)
})

test('renders one panel per graph definition once data arrives', async () => {
  renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])

  expect(await screen.findAllByTestId('graph-panel')).toHaveLength(2)
  expect(screen.getByText('CPU utilization')).toBeInTheDocument()
  expect(screen.getByText('Memory')).toBeInTheDocument()
})

test('states a readable headline over the technical detail when fetching fails', async () => {
  postSpy.mockRejectedValue(new Error('crash'))
  renderGroup()

  await waitFor(() => expect(notice()).toBeInTheDocument())
  expect(within(notice()!).getByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(within(notice()!).getByText('crash')).toBeInTheDocument()
  // The pill is silent; the announcement comes from the group's own region.
  expect(notice()).not.toHaveAttribute('role')
  expect(screen.getByRole('alert')).toBeInTheDocument()
})

test('states a server failure by the category the response carries, never its status code', async () => {
  postSpy.mockResolvedValue(
    apiFailure(500, 'Internal Server Error', 'The graph backend raised while resolving the query.')
  )
  renderGroup()

  await waitFor(() => expect(notice()).toBeInTheDocument())
  expect(within(notice()!).getByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(
    within(notice()!).getByText(
      'Internal Server Error: The graph backend raised while resolving the query.'
    )
  ).toBeInTheDocument()
  expect(notice()!.textContent).not.toMatch(/500|Traceback/)
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
})

test('states a request failure by its own category, again without the status code', async () => {
  postSpy.mockResolvedValue(apiFailure(404, 'Not Found', 'The requested graph does not exist.'))
  renderGroup()

  await waitFor(() => expect(notice()).toBeInTheDocument())
  expect(within(notice()!).getByText('Graph data could not be loaded.')).toBeInTheDocument()
  expect(
    within(notice()!).getByText('Not Found: The requested graph does not exist.')
  ).toBeInTheDocument()
  expect(notice()!.textContent).not.toMatch(/404|Traceback/)
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
})

test('retrying after a failure refetches both the graph and its overview', async () => {
  postSpy.mockRejectedValue(new Error('crash'))
  renderGroup()
  await screen.findByRole('button', { name: 'Retry' })

  // One call per useGraphData instance: the panel's own range and the brush overview's domain.
  expect(postSpy).toHaveBeenCalledTimes(2)
  postSpy.mockResolvedValue({
    data: FETCHED,
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)

  await fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(4))
  expect(await screen.findByTestId('graph-panel')).toBeInTheDocument()
  expect(notice()).not.toBeInTheDocument()
})

test('retrying one failed graph refetches that graph and its overview alone', async () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  postSpy.mockImplementation(async (_path: string, options: any) => {
    if (JSON.parse(options.body.internal).title === 'Memory') {
      throw new Error('crash')
    }
    return { data: FETCHED, error: undefined, response: new Response('{}', { status: 200 }) }
  })
  renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])
  const retry = await screen.findByRole('button', { name: 'Retry' })
  const requestsOnLoad = 2 * REQUESTS_PER_PANEL
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad))

  await fireEvent.click(retry)

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad + REQUESTS_PER_PANEL))
  expect(requestedGraphTitles().slice(requestsOnLoad)).toEqual(['Memory', 'Memory'])
})

test('keeps the panels on screen when a refetch fails, stating the error over them', async () => {
  renderGroup()
  expect(await screen.findByTestId('graph-panel')).toBeInTheDocument()

  postSpy.mockRejectedValue(new Error('gone'))
  await fireEvent.click(screen.getByText('pan'))
  await waitFor(() => expect(screen.getByText('gone')).toBeInTheDocument())

  expect(screen.getByTestId('graph-panel')).toBeInTheDocument()
})

test('acknowledges a retry in flight instead of leaving the error in place', async () => {
  postSpy.mockRejectedValue(new Error('crash'))
  renderGroup()
  await screen.findByRole('button', { name: 'Retry' })

  postSpy.mockReturnValue(new Promise(() => {}))
  await fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

  // No waiting out LOADING_AFFORDANCE_DELAY_MS: the click needs acknowledging at once.
  expect(within(notice()!).getByText('Loading data …')).toBeInTheDocument()
  expect(within(notice()!).queryByText('Graph data could not be loaded.')).not.toBeInTheDocument()
  expect(skeletons()).toHaveLength(0)
})

test("reports the response's own per-metric errors, which no retry would fix", async () => {
  postSpy.mockResolvedValue({
    data: { ...FETCHED, errors: ['The data backend is not reachable.'] },
    error: undefined,
    response: new Response('{}', { status: 200 })
  } as never)
  renderGroup()

  await waitFor(() => expect(notice()).toBeInTheDocument())
  expect(within(notice()!).getByText('The data backend is not reachable.')).toBeInTheDocument()
  // The panel still renders whatever data did resolve.
  expect(screen.getByTestId('graph-panel')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
})

test('fetches the graph with the initial range and the overview with the multiplied domain', async () => {
  renderGroup()

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
  const body = postSpy.mock.calls[0][1].body
  expect(JSON.parse(body.internal).graphs).toEqual([])
  expect(body.consolidation_function).toBe('max')
  const ranges = requestedRanges()
  expect(ranges).toContainEqual({ start: RANGE_START, end: RANGE_END, step: 60 })
  // 1000s active span → 7× multiplier → 7000s overview domain centered on the range.
  expect(ranges).toContainEqual({ start: RANGE_START - 3_000, end: RANGE_END + 3_000, step: 60 })
})

test('fetches no overview for graphs without a brush', async () => {
  const withoutBrush = (title: string): CmkTimeSeriesGraph => {
    const definition = makeGraphDefinition(title)
    return { ...definition, interaction: { ...definition.interaction, brush: 'disabled' } }
  }
  renderGroup([withoutBrush('CPU utilization'), withoutBrush('Memory')])

  await waitFor(() => expect(panels()).toHaveLength(2))

  expect(requestedRanges()).toEqual([
    { start: RANGE_START, end: RANGE_END, step: 60 },
    { start: RANGE_START, end: RANGE_END, step: 60 }
  ])
})

test('asks only the panel whose consolidation function was selected for data again', async () => {
  const PANEL_TITLES = ['CPU utilization', 'Memory']
  renderGroup(PANEL_TITLES.map(makeGraphDefinition))
  const requestsOnLoad = PANEL_TITLES.length * REQUESTS_PER_PANEL
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad))

  await fireEvent.click((await screen.findAllByText('consolidate by min'))[0]!)

  // Only the selected panel is asked again, so exactly one panel's worth of requests is added.
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad + REQUESTS_PER_PANEL))
  expect(requestedConsolidationsByGraphTitle().slice(requestsOnLoad)).toEqual([
    'CPU utilization: min',
    'CPU utilization: min'
  ])
  const stated = screen.getAllByTestId('panel-consolidation').map((node) => node.textContent)
  expect(stated).toEqual(['min', 'max'])
})

test('holds two graphs at independent consolidation functions simultaneously', async () => {
  const PANEL_TITLES = ['CPU utilization', 'Memory']
  renderGroup(PANEL_TITLES.map(makeGraphDefinition))
  const requestsOnLoad = PANEL_TITLES.length * REQUESTS_PER_PANEL
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad))

  await fireEvent.click((await screen.findAllByText('consolidate by min'))[0]!) // graph A -> min
  await fireEvent.click((await screen.findAllByText('consolidate by avg'))[1]!) // graph B -> avg

  await waitFor(() => {
    const stated = screen.getAllByTestId('panel-consolidation').map((node) => node.textContent)
    expect(stated).toEqual(['min', 'avg'])
  })
})

test('keeps a panel it did not refetch showing the data it already holds', async () => {
  const PANEL_TITLES = ['CPU utilization', 'Memory']
  renderGroup(PANEL_TITLES.map(makeGraphDefinition))
  const requestsOnLoad = PANEL_TITLES.length * REQUESTS_PER_PANEL
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad))
  expect(await screen.findAllByTestId('graph-panel')).toHaveLength(PANEL_TITLES.length)

  await fireEvent.click((await screen.findAllByText('consolidate by min'))[0]!)
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(requestsOnLoad + REQUESTS_PER_PANEL))

  const titles = screen.getAllByTestId('graph-panel').map((panel) => panel.textContent)
  expect(titles[0]).toContain('CPU utilization')
  expect(titles[1]).toContain('Memory')
})

test('fetches graph and overview with the combination mode from props', async () => {
  render(GraphGroup, {
    props: {
      initial_time_range_start: RANGE_START,
      initial_time_range_end: RANGE_END,
      graphs: [makeGraphDefinition('CPU utilization')],
      combination_mode: 'stacked' as const
    }
  })

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
  expect(postSpy.mock.calls[0][1].body.combination_mode).toBe('stacked')
  expect(postSpy.mock.calls[1][1].body.combination_mode).toBe('stacked')
})

test('refetches graph and overview when the global picker publishes a range', async () => {
  renderGroup()
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))

  const published = range(9, 10)
  useGlobalTimeRange().setActiveTimeRange(published, 'time_picker')

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(4))
  const start = epochSeconds(published.from)
  const end = epochSeconds(published.to)
  const ranges = requestedRanges().slice(2)
  expect(ranges).toContainEqual(expect.objectContaining({ start, end }))
  // 24h active span → 7× multiplier → the overview reseeds symmetrically around it.
  expect(ranges).toContainEqual(
    expect.objectContaining({ start: start - 3 * 86_400, end: end + 3 * 86_400 })
  )
})

test('a same-span panel commit (move) refetches the graph but keeps the overview fixed', async () => {
  renderGroup()
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))

  await fireEvent.click(await screen.findByText('pan'))

  // Only the main graph refetches; the moved window sits well inside the overview domain
  // (one span either side of it), so the overview must not be requested again.
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(3))
  expect(requestedRanges()[2]).toEqual({ ...PAN_TARGET, step: 60 })
  expect(postSpy).toHaveBeenCalledTimes(3)
})

test('a span-changing panel commit (resize/zoom) reseeds the overview domain', async () => {
  renderGroup()
  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))

  await fireEvent.click(await screen.findByText('zoom'))

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(4))
  const ranges = requestedRanges().slice(2)
  expect(ranges).toContainEqual({ ...ZOOM_TARGET, step: 60 })
  // 100s span → 7× multiplier → 700s overview domain centered on the new range.
  expect(ranges).toContainEqual({ start: RANGE_START - 200, end: RANGE_START + 500, step: 60 })
})

test('a panel reporting inspection pauses the live refresh', async () => {
  resetGlobalTimeState()
  useGlobalRefresh().resumeRefresh()
  renderGroup()

  await fireEvent.click(await screen.findByText('inspect'))

  expect(useGlobalRefresh().refreshPaused.value).toBe(true)
})

test('announces one message for the group rather than one per panel', async () => {
  renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])
  expect(await screen.findAllByTestId('graph-panel')).toHaveLength(2)

  postSpy.mockRejectedValue(new Error('gone'))
  await fireEvent.click(screen.getAllByText('pan')[0]!)
  await waitFor(() => expect(notices()).toHaveLength(2))

  // A pill over each panel, but a single live region for the whole group.
  expect(screen.getAllByRole('alert')).toHaveLength(1)
})

test('announces a failure over the lack of data of another graph', async () => {
  postSpy.mockImplementation(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    async (_path: string, init: any) =>
      JSON.parse(init.body.internal).title === 'Memory'
        ? apiFailure(500, 'Internal Server Error', 'gone')
        : { data: FETCHED_WITHOUT_DATA, error: undefined, response: new Response('{}') }
  )

  renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])

  expect(await screen.findByRole('alert')).toHaveTextContent('Graph data could not be loaded.')
})

test('derives the effective width from #main_page_content as container.right - group.left up until the maximum figure width', async () => {
  containerRight = 1_000
  groupLeft = 100
  const { container: containerA } = renderGroup()
  const panelA = await within(containerA as HTMLElement).findByTestId('graph-panel')
  expect(panelA.getAttribute('data-figure-width')).toBe('900')

  // same for a different set of container width and left inset
  containerRight = 1_400
  groupLeft = 40
  const { container: containerB } = renderGroup()
  const panelB = await within(containerB as HTMLElement).findByTestId('graph-panel')
  expect(panelB.getAttribute('data-figure-width')).toBe(`1360`)

  // figure width is clamped to the maximum value for an exceeding container
  containerRight = MAX_FIGURE_WIDTH + 200
  groupLeft = 40
  const { container: containerC } = renderGroup()
  const panelC = await within(containerC as HTMLElement).findByTestId('graph-panel')
  expect(panelC.getAttribute('data-figure-width')).toBe(`${MAX_FIGURE_WIDTH}`)
})

test("leaves room for the panels' own padding in the derived width", async () => {
  padPanels('20px')
  containerRight = 1_000
  groupLeft = 100
  renderGroup()

  const panel = await screen.findByTestId('graph-panel')
  expect(panel.getAttribute('data-figure-width')).toBe('860')
})

test('clamps the derived width to zero rather than going negative when the container is narrower than the inset', async () => {
  containerRight = 100
  groupLeft = 110
  renderGroup()

  await nextTick()
  expect(postSpy).not.toHaveBeenCalled()
  expect(screen.queryByTestId('graph-panel')).not.toBeInTheDocument()
})

test('a container resize gives every graph group on the page its new width', async () => {
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  renderGroup([makeGraphDefinition('CPU utilization')])
  renderGroup([makeGraphDefinition('Memory')])
  await waitFor(() => expect(panels()).toHaveLength(2))

  containerRight = 700
  deliverSize(700, 0)

  await waitFor(() =>
    expect([...panels()].map((panel) => panel.getAttribute('data-figure-width'))).toEqual([
      '700',
      '700'
    ])
  )
})

describe('GraphGroup - the height a skeleton holds', () => {
  // The page keeps the heights across tests, so each test has graph titles of its own.
  function reportPanelHeights(heightByTitle: Record<string, number>): void {
    deliverSizes((target) => {
      const title = Object.keys(heightByTitle).find((name) => target.textContent?.includes(name))
      return { width: 700, height: title === undefined ? 0 : heightByTitle[title]! }
    })
  }

  const skeletonHeights = (): string[] =>
    Array.from(skeletons(), (skeleton) => (skeleton as HTMLElement).style.height)

  useFakeResizeObserver(FakeResizeObserver)

  beforeEach(() => {
    vi.useFakeTimers()
  })

  test("a refetch's skeleton takes the box of the panel it covers", async () => {
    renderGroup([makeGraphDefinition('Disk throughput')])
    await vi.advanceTimersByTimeAsync(0)

    postSpy.mockReturnValue(new Promise(() => {}))
    await fireEvent.click(screen.getByText('pan'))
    await vi.advanceTimersByTimeAsync(1_000)

    expect(skeletonHeights()).toEqual(['100%'])
  })

  test('a group that mounts again holds the height of the panels it had', async () => {
    const { unmount } = renderGroup([makeGraphDefinition('Load average')])
    await vi.advanceTimersByTimeAsync(0)
    expect(panels()).toHaveLength(1)
    reportPanelHeights({ 'Load average': 512 })
    unmount()

    postSpy.mockReturnValue(new Promise(() => {}))
    renderGroup([makeGraphDefinition('Load average')])
    await nextTick()

    expect(skeletonHeights()).toEqual(['512px'])
  })

  test('a panel that is not rendered keeps the height it had', async () => {
    const { unmount } = renderGroup([makeGraphDefinition('Swap usage')])
    await vi.advanceTimersByTimeAsync(0)
    expect(panels()).toHaveLength(1)
    reportPanelHeights({ 'Swap usage': 377 })
    deliverSize(700, 0)
    unmount()

    postSpy.mockReturnValue(new Promise(() => {}))
    renderGroup([makeGraphDefinition('Swap usage')])
    await nextTick()

    expect(skeletonHeights()).toEqual(['377px'])
  })

  test('two groups with the same graph at other sizes keep their heights apart', async () => {
    const withLegend = renderGroup([makeGraphDefinition('Inode usage')])
    const withoutLegend = renderGroup([makeGraphDefinition('Inode usage')], { show_legend: false })
    await vi.advanceTimersByTimeAsync(0)
    expect(panels()).toHaveLength(2)
    deliverSizes((target) => ({
      width: 700,
      height: withLegend.container.contains(target)
        ? 583
        : withoutLegend.container.contains(target)
          ? 391
          : 0
    }))
    withLegend.unmount()
    withoutLegend.unmount()

    postSpy.mockReturnValue(new Promise(() => {}))
    renderGroup([makeGraphDefinition('Inode usage')])
    renderGroup([makeGraphDefinition('Inode usage')], { show_legend: false })
    await nextTick()

    expect(skeletonHeights()).toEqual(['583px', '391px'])
  })

  test('a notice in the place of a panel leaves its skeleton the estimated height', async () => {
    postSpy.mockRejectedValue(new Error('gone'))
    const { unmount } = renderGroup([makeGraphDefinition('Disk queue')])
    await vi.advanceTimersByTimeAsync(1_000)
    expect(notice()).toBeInTheDocument()
    deliverSize(700, 48)
    unmount()

    postSpy.mockReturnValue(new Promise(() => {}))
    renderGroup([makeGraphDefinition('Disk queue')])
    await nextTick()

    expect(skeletonHeights()).toEqual([''])
  })
})

describe('GraphGroup - graphs away from the view', () => {
  test('a graph away from the view keeps its skeleton and fetches nothing', async () => {
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
    renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])
    await nextTick()
    const [nearPanel, awayPanel] = document.querySelectorAll('.graphing-graph-group__panel')

    reportIntersection(nearPanel!, true)
    reportIntersection(awayPanel!, false)

    await waitFor(() => expect(panels()).toHaveLength(1))
    expect(skeletons()).toHaveLength(1)
    expect(new Set(requestedGraphTitles())).toEqual(new Set(['CPU utilization']))
  })

  test('a panel away from the view keeps its brush across a domain change', async () => {
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
    servedAsRequested()
    renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])
    await nextTick()
    const [nearPanel, awayPanel] = document.querySelectorAll('.graphing-graph-group__panel')
    reportIntersection(nearPanel!, true)
    reportIntersection(awayPanel!, true)
    await waitFor(() => expect(brushGeometries()).toHaveLength(2))
    const before = brushGeometries()[0]
    reportIntersection(awayPanel!, false)
    await nextTick()

    useGlobalTimeRange().setActiveTimeRange(range(1, 2), 'time_picker')
    await waitFor(() => expect(brushGeometries()[0]).not.toBe(before))

    expect(brushGeometries()[1]).toBe(brushGeometries()[0])
  })
})

describe('GraphGroup - inside a view widget', () => {
  let wrapper: HTMLElement

  // Mounts the group at the end of `chain`, an ancestor path below #dashlet_content_wrapper
  function renderInWidget(chain: Array<{ tag: string; style?: string }>) {
    wrapper = document.createElement('div')
    wrapper.id = DASHLET_CONTENT_WRAPPER_ID
    document.body.appendChild(wrapper)
    const mountPoint = chain.reduce<HTMLElement>((parent, { tag, style }) => {
      const element = document.createElement(tag)
      if (style !== undefined) {
        element.setAttribute('style', style)
      }
      return parent.appendChild(element)
    }, wrapper)
    return render(GraphGroup, {
      container: mountPoint,
      props: {
        initial_time_range_start: RANGE_START,
        initial_time_range_end: RANGE_END,
        graphs: [makeGraphDefinition('CPU utilization')]
      }
    })
  }

  beforeEach(() => {
    document.getElementById(MAIN_PAGE_CONTENT_ID)?.remove()
  })

  afterEach(() => {
    wrapper.remove()
  })

  test('derives the effective width from #dashlet_content_wrapper', async () => {
    containerRight = 800
    groupLeft = 50
    renderInWidget([{ tag: 'div' }])

    const panel = await screen.findByTestId('graph-panel')
    expect(panel.getAttribute('data-figure-width')).toBe(`${containerRight - groupLeft}`)
  })

  test('subtracts rendered right insets but not those of boxless elements or collapsed tables', async () => {
    containerRight = 800
    groupLeft = 50
    const tdPaddingRight = 8
    renderInWidget([
      { tag: 'div', style: 'display: contents; padding-right: 8px' },
      { tag: 'table', style: 'display: table; border-collapse: collapse; padding: 0 8px' },
      { tag: 'tbody' },
      { tag: 'tr' },
      { tag: 'td', style: `padding-right: ${tdPaddingRight}px` }
    ])

    const panel = await screen.findByTestId('graph-panel')
    // only the td's padding counts
    expect(panel.getAttribute('data-figure-width')).toBe(
      `${containerRight - groupLeft - tdPaddingRight}`
    )
  })
})

test('uses the supplied figure_width and never measures the page', async () => {
  const getElementById = vi.spyOn(document, 'getElementById')
  render(GraphGroup, {
    props: {
      initial_time_range_start: RANGE_START,
      initial_time_range_end: RANGE_END,
      graphs: [makeGraphDefinition('CPU utilization')],
      figure_width: 640
    }
  })

  const panel = await screen.findByTestId('graph-panel')
  expect(panel.getAttribute('data-figure-width')).toBe('640')
  expect(getElementById).not.toHaveBeenCalledWith(MAIN_PAGE_CONTENT_ID)
})

function brushBarFraction(): { left: number; width: number } | null {
  const rendered = screen.getByTestId('brush-geometry').textContent!
  if (rendered === 'none') {
    return null
  }
  const [domain, window] = rendered.split('|').map((pair) => pair.split(',').map(Number))
  const [domainStart, domainEnd] = domain as [number, number]
  const [windowStart, windowEnd] = window as [number, number]
  const span = domainEnd - domainStart
  return { left: (windowStart - domainStart) / span, width: (windowEnd - windowStart) / span }
}

const brushGeometries = (): (string | null)[] =>
  screen.getAllByTestId('brush-geometry').map((geometry) => geometry.textContent)

function servedAsRequested(): void {
  postSpy.mockImplementation(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    async (_path: string, init: any) => ({
      data: { ...FETCHED, time_range: init.body.requested_time_range },
      error: undefined,
      response: new Response('{}', { status: 200 })
    })
  )
}

// The strip used to be re-derived from the newly requested range at once while the bar still
// followed the data on screen, so for the length of the fetch the bar was measured against a
// strip it was never derived from, and sprang across the track when the data landed.
describe('GraphGroup - the brush across a range switch', () => {
  test('the bar holds its place while the new strip is still being fetched', async () => {
    servedAsRequested()
    renderGroup()
    await waitFor(() => expect(brushBarFraction()).not.toBeNull())
    const before = brushBarFraction()

    // Both fetches hang, so what stays on screen is the frame the switch left behind.
    postSpy.mockReturnValue(new Promise(() => {}))
    useGlobalTimeRange().setActiveTimeRange(range(1, 2), 'time_picker')
    await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2 * REQUESTS_PER_PANEL))
    await nextTick()

    expect(brushBarFraction()).toEqual(before)
  })

  test('the bar covers the same share of the track once the new strip lands', async () => {
    // A strip is a fixed multiple of its window, so a switch between two ranges the multiplier
    // treats alike must leave the bar exactly where it was.
    servedAsRequested()
    renderGroup()
    await waitFor(() => expect(brushBarFraction()).not.toBeNull())
    const before = brushBarFraction()!

    useGlobalTimeRange().setActiveTimeRange(range(1, 2), 'time_picker')
    await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2 * REQUESTS_PER_PANEL))
    await waitFor(() => expect(brushBarFraction()!.width).toBeCloseTo(before.width, 6))

    expect(brushBarFraction()!.left).toBeCloseTo(before.left, 6)
  })

  test('a strip that fails keeps the brush of its panel', async () => {
    servedAsRequested()
    renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')])
    await waitFor(() => expect(brushGeometries()).toHaveLength(2))
    const before = brushGeometries()[0]
    const served = postSpy.getMockImplementation()
    postSpy.mockImplementation(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      async (path: string, init: any) =>
        JSON.parse(init.body.internal).title === 'Memory'
          ? apiFailure(500, 'Internal Server Error', 'gone')
          : served(path, init)
    )

    useGlobalTimeRange().setActiveTimeRange(range(1, 2), 'time_picker')
    await waitFor(() => expect(brushGeometries()[0]).not.toBe(before))

    expect(brushGeometries()[1]).toBe(brushGeometries()[0])
  })
})

test('hands the fetched shaded regions to the panel that draws it', async () => {
  renderGroup([makeGraphDefinition('CPU utilization')])
  await screen.findAllByTestId('graph-panel')

  expect(screen.getByTestId('panel-shaded-regions').textContent).toBe('1')
})

test("threads each definition's configured y-axis to its own panel", async () => {
  const withRange = makeGraphDefinition('CPU utilization')
  withRange.options.y_axis = { unit: UNIT, vertical_range: { type: 'fixed', min: 1, max: 5 } }
  const withoutRange = makeGraphDefinition('Memory')

  renderGroup([withRange, withoutRange])
  await screen.findAllByTestId('graph-panel')

  const ranges = Array.from(document.querySelectorAll('[data-testid="panel-y-axis-range"]'))
  // The explicit range reaches the panel that carries it, and only that one.
  expect(ranges.map((el) => el.textContent)).toEqual(['5', 'none'])
})

describe('display options', () => {
  const attributesOf = (name: string): (string | null)[] =>
    Array.from(panels(), (panel) => panel.getAttribute(name))

  test('shows title, timestamp and both axes by default', async () => {
    renderGroup()
    await screen.findAllByTestId('graph-panel')

    expect(attributesOf('data-show-title')).toEqual(['true'])
    expect(attributesOf('data-show-timestamp')).toEqual(['true'])
    expect(attributesOf('data-show-value-axis')).toEqual(['true'])
    expect(attributesOf('data-show-time-axis')).toEqual(['true'])
    expect(attributesOf('data-min-value-axis-width')).toEqual([null])
  })

  test('forwards the switched-off options to every panel', async () => {
    renderGroup([makeGraphDefinition('CPU utilization'), makeGraphDefinition('Memory')], {
      show_title: false,
      show_vertical_axis: false,
      show_time_axis: false,
      min_value_axis_width: 48
    })
    await screen.findAllByTestId('graph-panel')

    expect(attributesOf('data-show-title')).toEqual(['false', 'false'])
    expect(attributesOf('data-show-value-axis')).toEqual(['false', 'false'])
    expect(attributesOf('data-show-time-axis')).toEqual(['false', 'false'])
    expect(attributesOf('data-min-value-axis-width')).toEqual(['48', '48'])
  })

  test("takes each panel's timestamp from its own graph definition", async () => {
    const withTimestamp = makeGraphDefinition('CPU utilization')
    const withoutTimestamp = makeGraphDefinition('Memory')
    withoutTimestamp.options.header.show_graph_time = false

    renderGroup([withTimestamp, withoutTimestamp])
    await screen.findAllByTestId('graph-panel')

    expect(attributesOf('data-show-timestamp')).toEqual(['true', 'false'])
  })
})
