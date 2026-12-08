/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { getLocalTimeZone } from '@internationalized/date'
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { nextTick } from 'vue'

import { loadMenu } from '@/graphing/api/burgerMenu.ts'
import GraphPanel from '@/graphing/components/GraphPanel.vue'
import type { Metric, TimeRange } from '@/graphing/components/TimeSeriesGraph'
import { MIN_ZOOM_TIME_RANGE_SECONDS } from '@/graphing/components/constants'
import { useGlobalPin } from '@/graphing/composables/useGlobalPin'
import type {
  BurgerMenuCallable,
  FetchAnswer,
  GraphPanelProps,
  RequestedTimeRange
} from '@/graphing/types'
import { binStart } from '@/graphing/utils/bins'
import { continuousTimeAxis } from '@/graphing/utils/timeRange'

import { localUnixSeconds } from '../utils/localTimeCases'

vi.mock('@/graphing/api/burgerMenu.ts', () => ({ loadMenu: vi.fn() }))

// Mock renders received metric titles and view props as text so tests can assert on
// visibility filtering and the interaction loop. Click targets are spans (not buttons)
// to keep the "panel renders no button" assertions meaningful.
vi.mock('@/graphing/components/TimeSeriesGraph', async () => {
  const { ref } = await import('vue')
  return {
    default: {
      inheritAttrs: false,
      // The panel calls the hint on the renderer instance, so the stub exposes one that counts.
      setup() {
        const maxZoomHintRequests = ref(0)
        const showMaxZoomHint = () => {
          maxZoomHintRequests.value += 1
        }
        return { maxZoomHintRequests, showMaxZoomHint }
      },
      props: [
        'metrics',
        'view_time_range',
        'inspecting',
        'highlightedMetricNames',
        'pinEnabled',
        'pinTime',
        'atMinTimeZoom',
        'consolidationFunction',
        'options',
        'showTimeAxis',
        'showValueAxis',
        'minValueAxisWidth',
        'binUnit',
        'minTimeRange'
      ],
      emits: ['zoom', 'pan', 'reset', 'pinCreate', 'pinAction', 'update:valueResolution'],
      template: `<div data-testid="time-series-graph">
      <span>{{ metrics.map((m) => m.metadata.title).join(",") }}</span>
      <span data-testid="renderer-y-axis-range">{{ options?.y_axis?.vertical_range?.max ?? 'none' }}</span>
      <span data-testid="renderer-y-axis-unit">{{ options?.y_axis?.unit?.notation ?? 'none' }}</span>
      <span data-testid="view-start">{{ view_time_range.start }}</span>
      <span data-testid="view-end">{{ view_time_range.end }}</span>
      <span data-testid="bin-unit">{{ binUnit }}</span>
      <span data-testid="min-time-range">{{ minTimeRange }}</span>
      <span data-testid="inspecting">{{ inspecting }}</span>
      <span data-testid="highlighted">{{ highlightedMetricNames.join(",") }}</span>
      <span data-testid="show-pin">{{ pinEnabled }}</span>
      <span data-testid="pin-time">{{ pinTime }}</span>
      <span data-testid="at-min-time-zoom">{{ atMinTimeZoom }}</span>
      <span data-testid="max-zoom-hint-requests">{{ maxZoomHintRequests }}</span>
      <span data-testid="renderer-consolidation">{{ consolidationFunction }}</span>
      <span data-testid="renderer-show-time-axis">{{ showTimeAxis }}</span>
      <span data-testid="renderer-show-value-axis">{{ showValueAxis }}</span>
      <span data-testid="renderer-value-axis-width">{{ minValueAxisWidth ?? 'none' }}</span>
      <span data-testid="emit-pin-create" @click="$emit('pinCreate', { time: 1234 })" />
      <span data-testid="emit-pin-action" @click="$emit('pinAction', { time: 1234 })" />
      <span
        data-testid="emit-time-zoom"
        @click="$emit('zoom', { timeRange: { start: 100, end: 200, step: 10 } })"
      />
      <span
        data-testid="emit-value-zoom"
        @click="$emit('zoom', { timeRange: view_time_range, valueRange: { min: 0, max: 10 } })"
      />
      <span
        data-testid="emit-pan"
        @click="$emit('pan', { timeRange: { start: 300, end: 400, step: 10 } })"
      />
      <span
        data-testid="emit-pan-wide"
        @click="$emit('pan', { timeRange: { start: 342, end: 4002, step: 10 } })"
      />
      <span data-testid="emit-reset" @click="$emit('reset')" />
      <span
        data-testid="emit-value-resolution"
        @click="$emit('update:valueResolution', 0.005)"
      />
    </div>`
    }
  }
})

vi.mock('@/graphing/components/GraphBrush/GraphBrush.vue', () => ({
  default: {
    inheritAttrs: false,
    props: [
      'metrics',
      'domain',
      'dataDomain',
      'window',
      'minSpan',
      'width',
      'plotLeft',
      'plotWidth',
      'pinTime'
    ],
    emits: ['update:requestedTimeRange'],
    data: () => ({ metricsChanges: 0 }),
    watch: {
      metrics(this: { metricsChanges: number }) {
        this.metricsChanges += 1
      }
    },
    template: `<div class="graphing-graph-brush">
      <span data-testid="brush-metrics-changes">{{ metricsChanges }}</span>
      <span data-testid="brush-window">{{ window.start }}-{{ window.end }}</span>
      <span data-testid="brush-domain">{{ domain.start }}-{{ domain.end }}</span>
      <span data-testid="brush-min-span">{{ minSpan }}</span>
      <span data-testid="brush-pin-time">{{ pinTime }}</span>
      <span
        data-testid="emit-brush-move"
        @click="$emit('update:requestedTimeRange', { start: 300, end: 400 }, 'translated_timerange')"
      />
      <span
        data-testid="emit-brush-resize"
        @click="$emit('update:requestedTimeRange', { start: 320, end: 380 }, 'changed_timerange_span')"
      />
    </div>`
  }
}))

// The panel always arms the pin, so it is stubbed to keep these tests off the network.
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

const UNIT: components['schemas']['ApiUnitFormat'] = {
  notation: 'decimal',
  symbol: '',
  precision: { type: 'auto', digits: 2 },
  convertible: true
}

const TIME_RANGE: TimeRange = { start: 1_781_524_800, end: 1_781_528_400, step: 300 }
const REQUESTED: RequestedTimeRange = { start: 1_781_524_800, end: 1_781_528_400 }
const LONG_AFTER_EVERY_WINDOW = 2_000_000_000

function answerLongAfter(requested: RequestedTimeRange, dataTimeRange: TimeRange): FetchAnswer {
  return {
    dataTimeRange,
    request: { ...requested, requestedAt: LONG_AFTER_EVERY_WINDOW }
  }
}
const ANSWER_TO_REQUESTED = answerLongAfter(REQUESTED, TIME_RANGE)
const FIGURE_WIDTH = 800

// All-disabled default keeps the "panel renders no button" assertions meaningful (zoom/pan
// controls and the burger all contribute buttons); tests opt into single capabilities.
const INTERACTION_NONE: GraphPanelProps['interaction'] = {
  burger: 'disabled',
  zoom: 'disabled',
  panning: 'disabled',
  hover: 'disabled',
  brush: 'disabled',
  pin: 'disabled'
}

function makeMetric(name: string, title: string): Metric {
  return {
    metadata: { name, title, unit: UNIT, color: '#ff0000', attributes: [] },
    render: { shape: 'area', stack: 'area', inverse: false },
    data_points: [1, 2, 3]
  }
}

const CPU = makeMetric('cpu', 'CPU')
const MEM = makeMetric('mem', 'Memory')

const BRUSH_SNAPSHOT: GraphPanelProps['brushSnapshot'] = {
  drawnDomain: { start: TIME_RANGE.start - 3 * 3_600, end: TIME_RANGE.end },
  window: { start: TIME_RANGE.start, end: TIME_RANGE.end },
  data: { metrics: [CPU], dataTimeRange: TIME_RANGE }
}

function renderPanelWithLegend(metrics: Metric[], hiddenMetricNames: string[] = []) {
  return render(GraphPanel, {
    props: {
      metrics,
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames,
      showLegend: true
    }
  })
}

/** The legend's visibility toggle for a metric; it is labelled with the metric's title. */
function eyeButtonFor(metricTitle: string): HTMLElement {
  return screen.getByRole('button', { name: metricTitle })
}

/** The legend row for a metric; hovering it is what emits the highlight. */
function legendRowFor(metricTitle: string): HTMLElement {
  return screen.getByRole('row', { name: new RegExp(metricTitle) })
}

/** The element carrying the plot's interaction state, which the renderer is mounted into. */
function plotWrapper(): HTMLElement {
  return screen.getByTestId('time-series-graph').parentElement!
}

// The mocked pin is a module-level singleton, so it has to be cleared between tests.
beforeEach(() => {
  vi.mocked(loadMenu).mockResolvedValue([])
  useGlobalPin().clearPin()
})

const MID_INTERVAL_REQUEST: RequestedTimeRange = { start: 1_781_524_937, end: 1_781_528_237 }
const RESOLUTION_OF_THE_SERVED_STEP = /5 min/
const ANY_RESOLUTION = /min/

function renderPanelForRequest(overrides: Partial<GraphPanelProps> = {}) {
  return render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter(MID_INTERVAL_REQUEST, TIME_RANGE),
      requestedTimeRange: MID_INTERVAL_REQUEST,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      ...overrides
    }
  })
}

test('draws the requested window rather than the wider range the fetch answered with', () => {
  renderPanelForRequest()

  expect(screen.getByTestId('view-start')).toHaveTextContent(String(MID_INTERVAL_REQUEST.start))
  expect(screen.getByTestId('view-end')).toHaveTextContent(String(MID_INTERVAL_REQUEST.end))
})

test('states the resolution the fetch resolved once one has landed', async () => {
  renderPanelForRequest({ showTimestamp: true })

  expect(await screen.findByText(RESOLUTION_OF_THE_SERVED_STEP)).toBeInTheDocument()
})

test('states no resolution until a fetch has resolved one', () => {
  renderPanelForRequest({ showTimestamp: true, answer: null })

  expect(screen.queryByText(ANY_RESOLUTION)).not.toBeInTheDocument()
})

test('does not render the legend when showLegend is not set', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  expect(document.querySelector('.graphing-graph-panel__legend')).not.toBeInTheDocument()
})

test('renders the legend when showLegend is true', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showLegend: true
    }
  })
  expect(document.querySelector('.graphing-graph-panel__legend')).toBeInTheDocument()
})

test('hands the value resolution the renderer reports up to the host', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  expect(emitted()['update:valueResolution']).toBeUndefined()

  await fireEvent.click(screen.getByTestId('emit-value-resolution'))

  expect(emitted()['update:valueResolution']).toEqual([[0.005]])
})

test('the brush bar shows the committed window, not the range the curves are drawn against', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      // A range from some earlier fetch, which is what the panel draws while awaiting data.
      answer: answerLongAfter({ start: 1, end: 2 }, { start: 1, end: 2, step: 300 }),
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, brush: 'enabled' },
      brushSnapshot: BRUSH_SNAPSHOT
    }
  })

  const { window } = BRUSH_SNAPSHOT!
  expect(screen.getByTestId('brush-window')).toHaveTextContent(`${window.start}-${window.end}`)
})

test('renders the context view when showBrush is set and a brush snapshot is supplied', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, brush: 'enabled' },
      brushSnapshot: BRUSH_SNAPSHOT
    }
  })
  expect(document.querySelector('.graphing-graph-brush')).toBeInTheDocument()
})

function renderPanelWithBrush() {
  return render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter({ start: 200, end: 300 }, TIME_RANGE),
      // Same span as the brush move below, so the published range is the moved one.
      requestedTimeRange: { start: 200, end: 300 },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, brush: 'enabled' },
      brushSnapshot: BRUSH_SNAPSHOT
    }
  })
}

test('a new brush snapshot over the same overview keeps the metrics the brush holds', async () => {
  const { rerender } = renderPanelWithBrush()

  await rerender({ brushSnapshot: { ...BRUSH_SNAPSHOT! } })

  expect(screen.getByTestId('brush-metrics-changes')).toHaveTextContent('0')
})

test.each([
  ['emit-brush-move', { start: 300, end: 400 }, 'translated_timerange'],
  ['emit-brush-resize', { start: 320, end: 380 }, 'changed_timerange_span']
] as const)(
  'a brush %s publishes the requested time range it reported',
  async (testId, range, kind) => {
    const { emitted } = renderPanelWithBrush()

    await fireEvent.click(screen.getByTestId(testId))

    expect(emitted()['update:requestedTimeRange']).toEqual([[range, kind]])
  }
)

test('a brushed window offers the reset affordance once it lands', async () => {
  const { rerender } = renderPanelWithBrush()
  await fireEvent.click(screen.getByTestId('emit-brush-move'))
  const brushed: RequestedTimeRange = { start: 300, end: 400 }

  await rerender({
    requestedTimeRange: brushed,
    answer: answerLongAfter(brushed, { ...brushed, step: 10 })
  })

  expect(screen.getByTestId('inspecting')).toHaveTextContent('true')
})

// The renderer stub pans to 300..400. With the same requested span the host republishes exactly
// that, and the fetch it triggers settles the drawn range on it: whatever is left of the reset
// affordance comes from the reset target alone.
const PANNED: RequestedTimeRange = { start: 300, end: 400 }
const PANNED_DATA: TimeRange = { ...PANNED, step: 10 }

async function pannedPanel() {
  const rendered = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter({ start: 200, end: 300 }, TIME_RANGE),
      requestedTimeRange: { start: 200, end: 300 },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  await fireEvent.click(screen.getByTestId('emit-pan'))
  return rendered
}

test("the panel's own pan echoing back keeps the reset affordance", async () => {
  const { rerender } = await pannedPanel()

  await rerender({
    requestedTimeRange: PANNED,
    answer: answerLongAfter(PANNED, PANNED_DATA),
    rangeChange: { version: 1, source: 0 }
  })

  expect(screen.getByTestId('inspecting')).toHaveTextContent('true')
})

test("a sibling panel's commit ends the reset affordance", async () => {
  const { rerender } = await pannedPanel()

  await rerender({
    requestedTimeRange: PANNED,
    answer: answerLongAfter(PANNED, PANNED_DATA),
    rangeChange: { version: 1, source: 1 }
  })

  expect(screen.getByTestId('inspecting')).toHaveTextContent('false')
})

test('does not render the context view when showBrush is not set', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      brushSnapshot: BRUSH_SNAPSHOT
    }
  })
  expect(document.querySelector('.graphing-graph-brush')).not.toBeInTheDocument()
})

// The renderer refuses a zoom drag on this flag, and it has to be read off the requested
// window: the served window is snapped to the data step, so it stays wider than the floor even
// at maximum zoom and would leave the limit unreachable.
test('reports time zoom at its floor once the requested window is the narrowest servable one', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      interaction: INTERACTION_NONE,
      requestedTimeRange: {
        start: 1_781_524_800,
        end: 1_781_524_800 + MIN_ZOOM_TIME_RANGE_SECONDS
      },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      // Served a step wider, as the backend does.
      answer: answerLongAfter(
        { start: 1_781_524_800, end: 1_781_524_800 + MIN_ZOOM_TIME_RANGE_SECONDS },
        { start: 1_781_524_800, end: 1_781_524_800 + MIN_ZOOM_TIME_RANGE_SECONDS + 60, step: 60 }
      )
    }
  })

  expect(screen.getByTestId('at-min-time-zoom')).toHaveTextContent('true')
})

test('does not report time zoom at its floor while the requested window is still wider', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      interaction: INTERACTION_NONE,
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH
    }
  })

  expect(screen.getByTestId('at-min-time-zoom')).toHaveTextContent('false')
})

const SIX_HOURS = 21_600
// The fixtures' start doubles as a boundary of the six-hourly grid.
const SIX_HOURLY_GRID_BOUNDARY = TIME_RANGE.start
const SERVED_SIX_HOURLY: TimeRange = {
  start: SIX_HOURLY_GRID_BOUNDARY - 8 * SIX_HOURS,
  end: SIX_HOURLY_GRID_BOUNDARY + 8 * SIX_HOURS,
  step: SIX_HOURS
}
// Ten minutes, mid-step: narrower than a single six-hourly step.
const REQUEST_NARROWER_THAN_A_STEP: RequestedTimeRange = {
  start: SIX_HOURLY_GRID_BOUNDARY + 1_000,
  end: SIX_HOURLY_GRID_BOUNDARY + 1_600
}
const PREVIOUS_WINDOW: RequestedTimeRange = {
  start: SIX_HOURLY_GRID_BOUNDARY - 7 * SIX_HOURS,
  end: SIX_HOURLY_GRID_BOUNDARY + 7 * SIX_HOURS
}

function renderPanelServedSixHourly(overrides: Partial<GraphPanelProps> = {}) {
  return render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter(REQUEST_NARROWER_THAN_A_STEP, SERVED_SIX_HOURLY),
      requestedTimeRange: REQUEST_NARROWER_THAN_A_STEP,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, zoom: 'enabled' },
      ...overrides
    }
  })
}

// The resolution a window is served at is only known once a fetch has answered, so the floor
// follows the data on screen: a coarse answer raises it above the configured minimum.
test('reports time zoom at its floor once the requested window holds the fewest samples the served resolution fills', () => {
  const floor = continuousTimeAxis().zoomFloor(SERVED_SIX_HOURLY)
  const atTheFloor = { start: SIX_HOURLY_GRID_BOUNDARY, end: SIX_HOURLY_GRID_BOUNDARY + floor }

  renderPanelServedSixHourly({
    requestedTimeRange: atTheFloor,
    answer: answerLongAfter(atTheFloor, SERVED_SIX_HOURLY)
  })

  expect(screen.getByTestId('at-min-time-zoom')).toHaveTextContent('true')
})

test('does not hold the requested window to the resolution of the data a fetch is replacing', () => {
  renderPanelServedSixHourly({ answer: answerLongAfter(PREVIOUS_WINDOW, SERVED_SIX_HOURLY) })

  expect(screen.getByTestId('at-min-time-zoom')).toHaveTextContent('false')
})

// A window the served resolution cannot fill stays the user's: the sample covering it is what
// there is to draw, and moving the window would be a zoom they did not make.
test('leaves a window the served resolution cannot fill where it was asked', () => {
  const { emitted } = renderPanelServedSixHourly()

  expect(emitted()['update:requestedTimeRange']).toBeUndefined()
  expect(screen.getByTestId('view-start')).toHaveTextContent(
    String(REQUEST_NARROWER_THAN_A_STEP.start)
  )
})

// A fetch, not a gesture, can be what finds the floor. The renderer states it once, on entering:
// an answer that keeps the window there has nothing new to say.
test('does not have the renderer state the floor while a fetch is out', () => {
  renderPanelServedSixHourly({ answer: answerLongAfter(PREVIOUS_WINDOW, SERVED_SIX_HOURLY) })

  expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('0')
})

test('does not have the renderer state the floor of a graph that cannot be zoomed', async () => {
  renderPanelServedSixHourly({ interaction: INTERACTION_NONE })

  await nextTick()

  expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('0')
})

test('has the renderer state the floor once a fetch lands too coarse for the request', async () => {
  const { rerender } = renderPanelServedSixHourly({
    answer: answerLongAfter(PREVIOUS_WINDOW, SERVED_SIX_HOURLY)
  })

  await rerender({ answer: answerLongAfter(REQUEST_NARROWER_THAN_A_STEP, SERVED_SIX_HOURLY) })

  expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('1')
})

test('has the renderer state the floor for a window mounted at it', async () => {
  renderPanelServedSixHourly()

  await waitFor(() => expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('1'))
})

test('does not have the floor restated when a refresh answers at the same resolution', async () => {
  const { rerender } = renderPanelServedSixHourly()

  await rerender({
    answer: answerLongAfter(REQUEST_NARROWER_THAN_A_STEP, { ...SERVED_SIX_HOURLY })
  })

  expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('1')
})

test('has the floor stated again once a later fetch lands the window back at it', async () => {
  const { rerender } = renderPanelServedSixHourly({
    answer: answerLongAfter(REQUEST_NARROWER_THAN_A_STEP, SERVED_SIX_HOURLY)
  })
  const wideEnough: RequestedTimeRange = {
    start: SIX_HOURLY_GRID_BOUNDARY,
    end: SIX_HOURLY_GRID_BOUNDARY + 4 * SIX_HOURS
  }

  await rerender({ requestedTimeRange: wideEnough })
  await rerender({ answer: answerLongAfter(wideEnough, { ...SERVED_SIX_HOURLY }) })
  await rerender({ requestedTimeRange: REQUEST_NARROWER_THAN_A_STEP })
  await rerender({
    answer: answerLongAfter(REQUEST_NARROWER_THAN_A_STEP, { ...SERVED_SIX_HOURLY })
  })

  expect(screen.getByTestId('max-zoom-hint-requests')).toHaveTextContent('2')
})

// The resolution of a window the brush selects is not known until it is fetched, so the brush is
// held only to the configured minimum; a coarse answer is drawn and stated like any other.
test('holds the brush to the configured minimum span', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, brush: 'enabled' },
      brushSnapshot: BRUSH_SNAPSHOT
    }
  })

  expect(screen.getByTestId('brush-min-span')).toHaveTextContent(
    String(MIN_ZOOM_TIME_RANGE_SECONDS)
  )
})

test('does not render GraphBurgerMenu when showBurgerMenu is not set', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  expect(screen.queryByRole('button', { name: 'Action menu' })).not.toBeInTheDocument()
})

test('does not render GraphBurgerMenu when the burger interaction is disabled', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      addTo: { type: 'test', specification: {}, internal: '{"graphs":[]}' },
      interaction: INTERACTION_NONE
    }
  })
  expect(screen.queryByRole('button', { name: 'Action menu' })).not.toBeInTheDocument()
})

test('renders GraphBurgerMenu when the burger interaction is enabled, and is accessible by role="button" and its "Action menu" aria label', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      addTo: { type: 'test', specification: {}, internal: '{"graphs":[]}' },
      interaction: { ...INTERACTION_NONE, burger: 'enabled' }
    }
  })
  expect(screen.getByRole('button', { name: 'Action menu' })).toBeInTheDocument()
})

test('a do-action from the header runs the callback with the graph the backends address', async () => {
  const onClick: BurgerMenuCallable = vi.fn()
  vi.mocked(loadMenu).mockResolvedValue([
    {
      heading: 'Export',
      actions: [{ label: 'Export as JSON', ariaLabel: 'Export as JSON', onClick }]
    }
  ])
  const specification = { graph_type: 'template', graph_id: 'cpu_load' }
  const internal = '{"graphs":[{"kind":"template"}]}'

  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      addTo: { type: 'test', specification, internal },
      interaction: { ...INTERACTION_NONE, burger: 'enabled' }
    }
  })

  const trigger = screen.getByRole('button', { name: 'Action menu' })
  await waitFor(() => expect(trigger).toBeEnabled())
  await fireEvent.click(trigger)
  await fireEvent.click(await screen.findByRole('menuitem', { name: 'Export as JSON' }))

  // Most add-to actions replay the specification, a custom graph takes the built graph itself, and
  // the export additionally needs the shown range.
  expect(onClick).toHaveBeenCalledWith({
    specification,
    internal,
    timeStart: REQUESTED.start,
    timeEnd: REQUESTED.end,
    consolidationFunction: 'max'
  })
})

test('after a value-zoom, the burger menu action includes the shown Y-axis range', async () => {
  const onClick: BurgerMenuCallable = vi.fn()
  vi.mocked(loadMenu).mockResolvedValue([
    { heading: 'Export', actions: [{ label: 'Export', ariaLabel: 'Export', onClick }] }
  ])

  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      addTo: { type: 'test', specification: {}, internal: '{"graphs":[]}' },
      interaction: { ...INTERACTION_NONE, burger: 'enabled' }
    }
  })

  await fireEvent.click(screen.getByTestId('emit-value-zoom'))
  await fireEvent.click(screen.getByRole('button', { name: 'Action menu' }))
  await fireEvent.click(await screen.findByRole('menuitem', { name: 'Export' }))

  expect(onClick).toHaveBeenCalledWith(expect.objectContaining({ valueRange: { min: 0, max: 10 } }))
})

async function selectConsolidationFromHeaderDropdown(label: string): Promise<void> {
  const user = userEvent.setup()
  await user.click(screen.getByRole('combobox', { name: 'Data aggregation' }))
  await user.click(await screen.findByRole('option', { name: label }))
}

function rendererConsolidation(): HTMLElement {
  return screen.getByTestId('renderer-consolidation')
}

function renderPanelWithConsolidation() {
  return render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showConsolidation: true
    }
  })
}

test('consolidates with max until the header selects otherwise', () => {
  renderPanelWithConsolidation()
  expect(rendererConsolidation()).toHaveTextContent('max')
})

test('reports the header selection to the host and hands it to the renderer', async () => {
  const { emitted } = renderPanelWithConsolidation()

  await selectConsolidationFromHeaderDropdown('Min')

  expect(emitted()['update:consolidationFn']).toEqual([['min']])
  expect(rendererConsolidation()).toHaveTextContent('min')
})

test('the burger menu addresses the graph with the selected consolidation function', async () => {
  const onClick: BurgerMenuCallable = vi.fn()
  vi.mocked(loadMenu).mockResolvedValue([
    { heading: 'Export', actions: [{ label: 'Export', ariaLabel: 'Export', onClick }] }
  ])
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      addTo: { type: 'test', specification: {}, internal: '{"graphs":[]}' },
      interaction: { ...INTERACTION_NONE, burger: 'enabled' },
      showConsolidation: true
    }
  })

  await selectConsolidationFromHeaderDropdown('Average')
  await fireEvent.click(screen.getByRole('button', { name: 'Action menu' }))
  await fireEvent.click(await screen.findByRole('menuitem', { name: 'Export' }))

  expect(onClick).toHaveBeenCalledWith(expect.objectContaining({ consolidationFunction: 'avg' }))
})

test('renders title when showTitle is true', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      title: 'Panel Title',
      showTitle: true
    }
  })
  expect(screen.getByText('Panel Title')).toBeInTheDocument()
})

test('applies legend-right modifier class when legendPosition is "right"', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      legendPosition: 'right'
    }
  })
  expect(
    document.querySelector('.graphing-graph-panel__container--legend-right')
  ).toBeInTheDocument()
})

test('does not apply legend-right modifier class when legendPosition is "bottom"', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      legendPosition: 'bottom'
    }
  })
  expect(
    document.querySelector('.graphing-graph-panel__container--legend-right')
  ).not.toBeInTheDocument()
})

test('the renderer receives the baseline view without inspection', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  expect(screen.getByTestId('view-start')).toHaveTextContent(String(TIME_RANGE.start))
  expect(screen.getByTestId('inspecting')).toHaveTextContent('false')
})

test('draws the window its data was fetched for while a newer one is fetched', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter(REQUESTED, {
        start: REQUESTED.start - 300,
        end: REQUESTED.end + 300,
        step: 300
      }),
      requestedTimeRange: { start: 100, end: 200 },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  expect(screen.getByTestId('view-start')).toHaveTextContent(String(REQUESTED.start))
})

test('a zoom intent from the renderer also publishes a requested time range update', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  await fireEvent.click(screen.getByTestId('emit-time-zoom'))

  expect(emitted()['update:requestedTimeRange']).toEqual([
    [{ start: 100, end: 200 }, 'changed_timerange_span']
  ])
})

test('a value-zoom intent from the renderer does not publish a requested time range update', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  await fireEvent.click(screen.getByTestId('emit-value-zoom'))

  expect(emitted()['update:requestedTimeRange']).toBeUndefined()
})

test('a pan intent from the renderer also publishes a requested time range update', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: answerLongAfter({ start: 200, end: 300 }, TIME_RANGE),
      // Same span as the pan below, so the published range is the panned one.
      requestedTimeRange: { start: 200, end: 300 },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  await fireEvent.click(screen.getByTestId('emit-pan'))

  expect(emitted()['update:requestedTimeRange']).toEqual([
    [{ start: 300, end: 400 }, 'translated_timerange']
  ])
})

test('a pan asks for the span that was requested, not the wider one that was served', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      // Served a step wider than requested, as the backend does.
      answer: answerLongAfter(REQUESTED, { start: 1_781_524_800, end: 1_781_528_460, step: 60 }),
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  // The renderer pans the served window, so it hands over the wider span.
  await fireEvent.click(screen.getByTestId('emit-pan-wide'))

  expect(emitted()['update:requestedTimeRange']).toEqual([
    [{ start: 342, end: 3_942 }, 'translated_timerange']
  ])
})

describe('reporting inspection to the host', () => {
  test.each([
    ['a value-zoom', 'emit-value-zoom'],
    ['a time-zoom', 'emit-time-zoom'],
    ['a pan', 'emit-pan']
  ])('%s intent from the renderer reports inspection', async (_gesture, emitTestId) => {
    const { emitted } = render(GraphPanel, {
      props: {
        metrics: [CPU],
        answer: ANSWER_TO_REQUESTED,
        requestedTimeRange: REQUESTED,
        panelKey: 0,
        figureWidth: FIGURE_WIDTH,
        interaction: INTERACTION_NONE
      }
    })

    await fireEvent.click(screen.getByTestId(emitTestId))

    expect(emitted()['inspect']).toHaveLength(1)
  })

  test.each([
    ['a brush move', 'emit-brush-move'],
    ['a brush resize', 'emit-brush-resize']
  ])('%s reports inspection', async (_gesture, emitTestId) => {
    const { emitted } = renderPanelWithBrush()

    await fireEvent.click(screen.getByTestId(emitTestId))

    expect(emitted()['inspect']).toHaveLength(1)
  })

  test('a reset intent does not report inspection', async () => {
    const { emitted } = render(GraphPanel, {
      props: {
        metrics: [CPU],
        answer: ANSWER_TO_REQUESTED,
        requestedTimeRange: REQUESTED,
        panelKey: 0,
        figureWidth: FIGURE_WIDTH,
        interaction: INTERACTION_NONE
      }
    })

    await fireEvent.click(screen.getByTestId('emit-reset'))

    expect(emitted()['inspect']).toBeUndefined()
  })
})

test('a reset intent from the renderer also publishes a requested time range update', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  await fireEvent.click(screen.getByTestId('emit-time-zoom'))

  await fireEvent.click(screen.getByTestId('emit-reset'))

  expect(emitted()['update:requestedTimeRange']).toEqual([
    [{ start: 100, end: 200 }, 'changed_timerange_span'],
    [{ start: TIME_RANGE.start, end: TIME_RANGE.end }, 'changed_timerange_span']
  ])
})

test('a reset intent from the renderer restores the baseline view', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  await fireEvent.click(screen.getByTestId('emit-time-zoom'))

  await fireEvent.click(screen.getByTestId('emit-reset'))

  expect(screen.getByTestId('view-start')).toHaveTextContent(String(TIME_RANGE.start))
  expect(screen.getByTestId('inspecting')).toHaveTextContent('false')
})

test('the renderer receives every metric when none are hidden', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('CPU,Memory')
})

test('hiding a metric via the legend eye removes it from what TimeSeriesGraph receives', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showLegend: true
    }
  })
  const cpuRow = screen.getByText('CPU').closest('tr')!

  await fireEvent.click(cpuRow.querySelector('button')!)

  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('Memory')
  expect(screen.getByTestId('time-series-graph')).not.toHaveTextContent('CPU')
})

test('a metric hidden via the hiddenMetricNames model is filtered from the renderer', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      hiddenMetricNames: ['cpu'],
      interaction: INTERACTION_NONE
    }
  })

  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('Memory')
  expect(screen.getByTestId('time-series-graph')).not.toHaveTextContent('CPU')
})

test('toggling a metric requests no new data', async () => {
  const { emitted } = render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showLegend: true
    }
  })
  await fireEvent.click(eyeButtonFor('CPU'))

  expect(emitted()['update:requestedTimeRange']).toBeUndefined()
})

test('un-hiding a metric restores it to the renderer, and so to the tooltip', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu'],
      showLegend: true
    }
  })
  await fireEvent.click(eyeButtonFor('CPU'))

  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('CPU,Memory')
})

test('toggling two of five metrics hides exactly those two', async () => {
  const metrics = [
    makeMetric('cpu', 'CPU'),
    makeMetric('mem', 'Memory'),
    makeMetric('disk', 'Disk'),
    makeMetric('net', 'Network'),
    makeMetric('swap', 'Swap')
  ]
  render(GraphPanel, {
    props: {
      metrics,
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showLegend: true
    }
  })

  await fireEvent.click(eyeButtonFor('CPU'))
  await fireEvent.click(eyeButtonFor('Network'))

  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('Memory,Disk,Swap')
})

test('hovering a legend row propagates the highlight to the renderer', async () => {
  renderPanelWithLegend([CPU, MEM])
  const cpuRow = legendRowFor('CPU')

  await fireEvent.mouseEnter(cpuRow)

  expect(screen.getByTestId('highlighted')).toHaveTextContent('cpu')
})

test('leaving a legend row clears the highlight again', async () => {
  renderPanelWithLegend([CPU, MEM])
  const cpuRow = legendRowFor('CPU')
  await fireEvent.mouseEnter(cpuRow)

  await fireEvent.mouseLeave(cpuRow)

  expect(screen.getByTestId('highlighted')).toBeEmptyDOMElement()
})

function statsOfLegendRow(metricTitle: string): string[] {
  const row = legendRowFor(metricTitle)
  return [...row.querySelectorAll('td')].slice(-4).map((cell) => cell.textContent!.trim())
}

test('the legend leaves out the newest sample, which a window ending now does not draw', () => {
  const sampleCount = (TIME_RANGE.end - TIME_RANGE.start) / TIME_RANGE.step
  const steady = {
    ...makeMetric('steady', 'Steady'),
    data_points: Array.from({ length: sampleCount }, () => 5)
  }
  const jumpingInTheNewestSample = {
    ...makeMetric('jumping', 'Jumping'),
    data_points: [...Array.from({ length: sampleCount - 1 }, () => 5), 9]
  }

  render(GraphPanel, {
    props: {
      metrics: [steady, jumpingInTheNewestSample],
      answer: {
        dataTimeRange: TIME_RANGE,
        request: { ...REQUESTED, requestedAt: REQUESTED.end }
      },
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      showLegend: true
    }
  })

  expect(statsOfLegendRow('Jumping')).toEqual(statsOfLegendRow('Steady'))
})

test('hiding every metric keeps the frame and states why', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu', 'mem'],
      showLegend: true
    }
  })

  expect(screen.getByText('All metrics are hidden')).toBeInTheDocument()
  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
  expect(plotWrapper()).toHaveClass('graphing-graph-panel__plot--inert')
})

test('bringing one metric back clears the empty state', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu', 'mem'],
      showLegend: true
    }
  })

  await fireEvent.click(eyeButtonFor('CPU'))

  expect(screen.queryByText('All metrics are hidden')).not.toBeInTheDocument()
  expect(screen.getByTestId('time-series-graph')).toHaveTextContent('CPU')
  expect(plotWrapper()).not.toHaveClass('graphing-graph-panel__plot--inert')
})

// Without this the persisted pin is loaded but never drawn.
test('the renderer is told to offer the pin affordance', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: { ...INTERACTION_NONE, pin: 'enabled' }
    }
  })

  expect(screen.getByTestId('show-pin')).toHaveTextContent('true')
})

test('a pin intent from the renderer stores the pinned time', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  await fireEvent.click(screen.getByTestId('emit-pin-create'))

  expect(screen.getByTestId('pin-time')).toHaveTextContent('1234')
})

test('acting on an existing pin removes it', async () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })
  await fireEvent.click(screen.getByTestId('emit-pin-create'))

  await fireEvent.click(screen.getByTestId('emit-pin-action'))

  expect(screen.getByTestId('pin-time')).toBeEmptyDOMElement()
})

test('draws its frame from the requested range before any data has arrived', () => {
  // A distinct window from REQUESTED/TIME_RANGE, which share a start, so the assertion can tell
  // which range the frame was built from.
  render(GraphPanel, {
    props: {
      metrics: [],
      answer: null,
      requestedTimeRange: { start: 1_700_000_000, end: 1_700_003_600 },
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
  expect(screen.getByTestId('view-start')).toHaveTextContent('1700000000')
})

test('keeps the all-hidden message when data arrived but nothing is shown', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu']
    }
  })

  // The empty frame must not swallow this case: hidden metrics are not the same as none.
  expect(screen.getByText('All metrics are hidden')).toBeInTheDocument()
  expect(screen.getByTestId('time-series-graph')).toBeInTheDocument()
})

test('a window that returned no metrics does not blame hiding for the empty frame', () => {
  render(GraphPanel, {
    props: {
      metrics: [],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE
    }
  })

  // Nothing was hidden; the host states why the frame is empty.
  expect(screen.queryByText('All metrics are hidden')).not.toBeInTheDocument()
})

test('leaves an all-null panel to its host even when every metric is hidden', () => {
  render(GraphPanel, {
    props: {
      metrics: [
        { ...CPU, data_points: [null, null, null] },
        { ...MEM, data_points: [null, null, null] }
      ],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu', 'mem'],
      showLegend: true
    }
  })

  // Hiding curves that hold nothing explains nothing; the host states the emptiness instead.
  expect(screen.queryByText('All metrics are hidden')).not.toBeInTheDocument()
})

test('keeps the all-hidden message up while a refetch is out', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU, MEM],
      answer: answerLongAfter(
        { start: REQUESTED.start - 3_600, end: REQUESTED.end - 3_600 },
        TIME_RANGE
      ),
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      hiddenMetricNames: ['cpu', 'mem'],
      showLegend: true
    }
  })

  // Hiding is the user's own choice about metrics still on screen, so a fetch does not unsay it.
  expect(screen.getByText('All metrics are hidden')).toBeInTheDocument()
})

test('forwards a provided y-axis, explicit range included, into the renderer options', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      yAxis: { unit: UNIT, vertical_range: { type: 'fixed', min: 1, max: 5 } }
    }
  })

  expect(screen.getByTestId('renderer-y-axis-range')).toHaveTextContent('5')
})

test('derives the renderer y-axis from the metrics when none is provided', () => {
  render(GraphPanel, {
    props: {
      metrics: [CPU],
      answer: ANSWER_TO_REQUESTED,
      requestedTimeRange: REQUESTED,
      panelKey: 0,
      figureWidth: FIGURE_WIDTH,
      interaction: INTERACTION_NONE,
      yAxis: null
    }
  })

  // The unit comes from the metric, and no explicit range is invented.
  expect(screen.getByTestId('renderer-y-axis-unit')).toHaveTextContent('decimal')
  expect(screen.getByTestId('renderer-y-axis-range')).toHaveTextContent('none')
})

test('defaults the renderer to drawing both axes', () => {
  renderPanelForRequest()

  expect(screen.getByTestId('renderer-show-time-axis')).toHaveTextContent('true')
  expect(screen.getByTestId('renderer-show-value-axis')).toHaveTextContent('true')
  expect(screen.getByTestId('renderer-value-axis-width')).toHaveTextContent('none')
})

test('hands the renderer the axis options it was given', () => {
  renderPanelForRequest({ showTimeAxis: false, showValueAxis: false, minValueAxisWidth: 48 })

  expect(screen.getByTestId('renderer-show-time-axis')).toHaveTextContent('false')
  expect(screen.getByTestId('renderer-show-value-axis')).toHaveTextContent('false')
  expect(screen.getByTestId('renderer-value-axis-width')).toHaveTextContent('48')
})

describe('a panel of bar metrics', () => {
  const HOUR = 3600
  const NOW = Date.UTC(2026, 0, 1, 10, 37) / 1000
  const LAST_FOUR_HOURS = { start: NOW - 4 * HOUR, end: NOW }

  beforeEach(() => {
    vi.useFakeTimers({ now: NOW * 1000, toFake: ['Date'] })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  const SERVED = {
    start: Date.UTC(2026, 0, 1, 5) / 1000,
    end: Date.UTC(2026, 0, 1, 11) / 1000,
    step: HOUR
  }

  function renderBarPanel() {
    return renderPanelForRequest({
      binUnit: 'hour',
      requestedTimeRange: LAST_FOUR_HOURS,
      answer: answerLongAfter(LAST_FOUR_HOURS, SERVED)
    })
  }

  test('draws from the bin that holds the start up to now, inside the open bin', () => {
    renderBarPanel()

    expect(screen.getByTestId('view-start')).toHaveTextContent(
      String(binStart('hour', LAST_FOUR_HOURS.start, getLocalTimeZone()))
    )
    expect(screen.getByTestId('view-end')).toHaveTextContent(String(NOW))
  })

  test('bins the bars by the unit and zooms no deeper than one bin', () => {
    renderBarPanel()

    expect(screen.getByTestId('bin-unit')).toHaveTextContent('hour')
    expect(screen.getByTestId('min-time-range')).toHaveTextContent(String(HOUR))
  })

  // prettier-ignore
  test.each([
    { name: 'a 3 h view on the planned grid', step: HOUR, span: 3 * HOUR, awaitingData: false, atFloor: false, floor: HOUR },
    { name: 'a 1 h view on the planned grid', step: HOUR, span: HOUR, awaitingData: false, atFloor: true, floor: HOUR },
    { name: 'a 1 h view on a grid finer than a bin', step: 15 * 60, span: HOUR, awaitingData: false, atFloor: true, floor: HOUR },
    { name: 'a 6 h view on a six-hour grid', step: 6 * HOUR, span: 6 * HOUR, awaitingData: false, atFloor: true, floor: 6 * HOUR },
    { name: 'a 2 h view on a 90 min grid', step: 90 * 60, span: 2 * HOUR, awaitingData: false, atFloor: true, floor: 2 * HOUR },
    { name: 'a 2 h view while a fetch is out', step: 6 * HOUR, span: 2 * HOUR, awaitingData: true, atFloor: false, floor: HOUR }
  ])('refuses a time zoom where it clamps it, for $name', ({ step, span, awaitingData, atFloor, floor }) => {
    const requestedTimeRange = { start: NOW - span, end: NOW }
    renderPanelForRequest({
      binUnit: 'hour',
      requestedTimeRange,
      answer: answerLongAfter(awaitingData ? { start: NOW - step, end: NOW } : requestedTimeRange, {
        start: NOW - span - step,
        end: NOW + step,
        step
      })
    })

    expect(screen.getByTestId('at-min-time-zoom')).toHaveTextContent(String(atFloor))
    expect(screen.getByTestId('min-time-range')).toHaveTextContent(String(floor))
  })
})

describe('the pin column of the legend', () => {
  const STEP = 300
  const WINDOW_START = localUnixSeconds(2026, 11, 30, 16, 0)
  const WINDOW: TimeRange = { start: WINDOW_START, end: WINDOW_START + 6 * STEP, step: STEP }
  const AT_16_15 = WINDOW_START + 3 * STEP
  const SERIES: Metric = { ...makeMetric('cpu', 'CPU'), data_points: [10, 20, 30, 40, 50, 60] }

  function renderPinnablePanel(
    interaction: Partial<GraphPanelProps['interaction']> = { pin: 'enabled' }
  ) {
    const requested = { start: WINDOW.start, end: WINDOW.end }
    return render(GraphPanel, {
      props: {
        metrics: [SERIES],
        answer: answerLongAfter(requested, WINDOW),
        requestedTimeRange: requested,
        panelKey: 0,
        figureWidth: FIGURE_WIDTH,
        interaction: { ...INTERACTION_NONE, ...interaction },
        showLegend: true,
        brushSnapshot: {
          drawnDomain: { start: WINDOW.start - 3 * 3_600, end: WINDOW.end },
          window: requested,
          data: { metrics: [SERIES], dataTimeRange: WINDOW }
        }
      }
    })
  }

  function pinColumnHeader(): HTMLElement | null {
    return screen.queryByRole('columnheader', { name: /^Pinned:/ })
  }

  function lastCellOf(metricTitle: string): string {
    return [...legendRowFor(metricTitle).querySelectorAll('td')].at(-1)!.textContent!.trim()
  }

  test('the pin column holds the sample that covers the pin time', () => {
    useGlobalPin().setPin(AT_16_15)
    renderPinnablePanel()

    expect(lastCellOf('CPU')).toBe('30')
  })

  test('a pin outside the window adds no column', () => {
    useGlobalPin().setPin(WINDOW.end + STEP)
    renderPinnablePanel()

    expect(pinColumnHeader()).not.toBeInTheDocument()
  })

  test('a graph without the pin adds no column for a pin in its window', () => {
    useGlobalPin().setPin(AT_16_15)
    renderPinnablePanel({ pin: 'disabled' })

    expect(pinColumnHeader()).not.toBeInTheDocument()
  })

  test('removing the pin in the legend drops the column', async () => {
    useGlobalPin().setPin(AT_16_15)
    renderPinnablePanel()

    await fireEvent.click(screen.getByRole('button', { name: 'Remove pin' }))

    expect(pinColumnHeader()).not.toBeInTheDocument()
  })

  test.each([
    { name: 'a pin in the window', pinTime: AT_16_15, shown: String(AT_16_15) },
    { name: 'a pin outside the window', pinTime: WINDOW.end + STEP, shown: '' }
  ])('the brush dates $name only while it is in view', ({ pinTime, shown }) => {
    useGlobalPin().setPin(pinTime)
    renderPinnablePanel({ pin: 'enabled', brush: 'enabled' })

    expect(screen.getByTestId('brush-pin-time').textContent).toBe(shown)
  })

  test('with a brush, the legend leaves the pinned date to the brush', () => {
    useGlobalPin().setPin(AT_16_15)
    renderPinnablePanel({ pin: 'enabled', brush: 'enabled' })

    expect(screen.queryByText(/^Pinned date:/)).not.toBeInTheDocument()
  })

  test('without a brush, the legend shows the pinned date above the table', () => {
    useGlobalPin().setPin(AT_16_15)
    renderPinnablePanel()

    expect(screen.getByText('Pinned date: 2026-11-30')).toBeInTheDocument()
  })
})
