/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen } from '@testing-library/vue'

import type { HorizontalLine, Metric } from '@/graphing/components/TimeSeriesGraph'
import type { M4Bucket } from '@/graphing/components/TimeSeriesGraph/decimation/types'
import {
  type StackedSeries,
  computeStackedSeries
} from '@/graphing/components/TimeSeriesGraph/render/stacked'
import GraphLegend from '@/graphing/components/legend/GraphLegend.vue'

import { localUnixSeconds } from '../../utils/localTimeCases'

// A single-sample bucket so every consolidation (min/max/avg) resolves to the same value,
// matching the fixture already used in TimeSeriesGraph/render/stacked.test.ts.
const LINE_UNIT: HorizontalLine['unit'] = {
  notation: 'decimal',
  symbol: '%',
  precision: { type: 'auto', digits: 2 },
  convertible: true
}

function makeBucket(value: number): M4Bucket {
  return {
    startTime: 0,
    endTime: 1,
    gap: false,
    minValue: value,
    maxValue: value,
    minValueTime: 0,
    maxValueTime: 0,
    firstValue: value,
    firstValueTime: 0,
    lastValue: value,
    lastValueTime: 0,
    sampleCount: 1,
    valueSum: value
  }
}

const UNIT: Metric['metadata']['unit'] = {
  notation: 'decimal',
  symbol: '',
  precision: { type: 'auto', digits: 2 },
  convertible: true
}

function makeMetric(name: string, title: string, dataPoints: (number | null)[]): Metric {
  return {
    metadata: { name, title, unit: UNIT, color: '#ff0000', attributes: [] },
    render: { shape: 'area', stack: 'area', inverse: false },
    data_points: dataPoints
  }
}

function makeMetricWithStack(name: string, title: string, stack: string | null): Metric {
  return {
    metadata: { name, title, unit: UNIT, color: '#ff0000', attributes: [] },
    render:
      stack === null ? { shape: 'line', inverse: false } : { shape: 'area', stack, inverse: false },
    data_points: [1]
  }
}

function makeMirroredMetric(name: string, title: string, stack: string | null): Metric {
  return {
    metadata: { name, title, unit: UNIT, color: '#ff0000', attributes: [] },
    render:
      stack === null ? { shape: 'line', inverse: true } : { shape: 'area', stack, inverse: true },
    data_points: [1]
  }
}

function legendRowTitles(container: Element): (string | undefined)[] {
  return Array.from(container.querySelectorAll('.graphing-graph-legend__name')).map((el) =>
    el.textContent?.trim()
  )
}

// Only OpenTelemetry metrics series arrive with attributes.
const REQUESTS: Metric = {
  metadata: {
    name: 'requests',
    title: 'Requests',
    unit: UNIT,
    color: '#ff0000',
    attributes: [
      { kind: 'resource', name: 'host.arch', value: 'x64' },
      { kind: 'data_point', name: 'status', value: '304' }
    ]
  },
  render: { shape: 'line', inverse: false },
  data_points: [1, 2]
}

const CPU = makeMetric('cpu', 'CPU', [10, 20, 30])
const MEM = makeMetric('mem', 'Memory', [100, 200, 300])
const WARN_LINE: HorizontalLine = {
  name: 'scalar_of(warning,rrd_metric(h/svc/util))',
  title: 'Warning',
  value: 80,
  unit: LINE_UNIT,
  color: '#ffaa00'
}
const CRIT_LINE: HorizontalLine = {
  name: 'scalar_of(critical,rrd_metric(h/svc/util))',
  title: 'Critical',
  value: 90,
  unit: LINE_UNIT,
  color: '#ff0000'
}

test('renders one row per metric', () => {
  render(GraphLegend, { props: { metrics: [CPU, MEM] } })
  expect(screen.getByText('CPU')).toBeInTheDocument()
  expect(screen.getByText('Memory')).toBeInTheDocument()
})

test('clicking the metric count hides every metric', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], hiddenMetricNames: [] }
  })
  await fireEvent.click(screen.getByRole('button', { name: /2 metrics/ }))
  expect(emitted()['update:hiddenMetricNames']).toEqual([[['cpu', 'mem']]])
})

test('clicking the metric count with everything hidden shows every metric', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], hiddenMetricNames: ['cpu', 'mem'] }
  })
  await fireEvent.click(screen.getByRole('button', { name: /2 metrics/ }))
  expect(emitted()['update:hiddenMetricNames']).toEqual([[[]]])
})

test('the count states how many of the metrics are currently visible', () => {
  const metrics = Array.from({ length: 26 }, (_, i) => makeMetric(`m${i}`, `Metric ${i}`, [i]))
  render(GraphLegend, {
    props: { metrics, hiddenMetricNames: metrics.slice(3).map((m) => m.metadata.name) }
  })

  expect(screen.getByText('3 of 26 metrics are visible')).toBeInTheDocument()
})

test('clicking a visible metric eye emits update:hiddenMetricNames with that name added', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], hiddenMetricNames: [] }
  })
  const cpuRow = screen.getByText('CPU').closest('tr')!
  await fireEvent.click(cpuRow.querySelector('button')!)
  expect(emitted()['update:hiddenMetricNames']).toEqual([[['cpu']]])
})

test('clicking a hidden metric eye emits update:hiddenMetricNames with that name removed', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU], hiddenMetricNames: ['cpu'] }
  })
  const cpuRow = screen.getByText('CPU').closest('tr')!
  await fireEvent.click(cpuRow.querySelector('button')!)
  expect(emitted()['update:hiddenMetricNames']).toEqual([[[]]])
})

test('hovering a metric row emits its name, and leaving clears the highlight', async () => {
  const { emitted } = render(GraphLegend, { props: { metrics: [CPU] } })
  const row = screen.getByText('CPU').closest('tr')!
  await fireEvent.mouseEnter(row)
  await fireEvent.mouseLeave(row)
  expect(emitted()['hoverMetrics']).toEqual([[['cpu']], [[]]])
})

// An entry that jumps position when clicked is impossible to re-find.
test('hiding a metric leaves the row order untouched', () => {
  const disk = makeMetric('disk', 'Disk', [1, 2, 3])

  const { container } = render(GraphLegend, {
    props: { metrics: [CPU, MEM, disk], hiddenMetricNames: ['mem'] }
  })

  const names = Array.from(container.querySelectorAll('.graphing-graph-legend__name')).map((el) =>
    el.textContent?.trim()
  )
  expect(names).toEqual(['Disk', 'Memory', 'CPU'])
})

test('a hidden metric keeps its entry, with its toggle showing it is off', () => {
  render(GraphLegend, { props: { metrics: [CPU, MEM], hiddenMetricNames: ['cpu'] } })

  expect(screen.getByRole('button', { name: 'CPU' })).toHaveAttribute('aria-pressed', 'false')
  expect(screen.getByRole('button', { name: 'Memory' })).toHaveAttribute('aria-pressed', 'true')
})

test('horizontal lines render their value with their unit, as metric values are', () => {
  const line: HorizontalLine = {
    name: 'scalar_of(warning,rrd_metric(h/svc/util))',
    title: 'Warning',
    value: 80,
    unit: LINE_UNIT,
    color: '#ffaa00'
  }
  render(GraphLegend, { props: { metrics: [CPU], horizontalLines: [line] } })
  expect(screen.getByText('Warning')).toBeInTheDocument()
  const warningRow = screen.getByText('Warning').closest('tr')!
  // Not the bare '80': a threshold is read against the metric it bounds, so it carries its unit.
  expect(warningRow).toHaveTextContent(/80\s*%/)
})

test('clicking a horizontal line eye emits update:hiddenLineNames with that name added', async () => {
  const line: HorizontalLine = {
    name: 'scalar_of(warning,rrd_metric(h/svc/util))',
    title: 'Warning',
    value: 80,
    unit: LINE_UNIT,
    color: '#ffaa00'
  }
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU], horizontalLines: [line], hiddenLineNames: [] }
  })
  const warningRow = screen.getByText('Warning').closest('tr')!
  await fireEvent.click(warningRow.querySelector('button')!)
  expect(emitted()['update:hiddenLineNames']).toEqual([
    [['scalar_of(warning,rrd_metric(h/svc/util))']]
  ])
})

test('clicking a hidden horizontal line eye emits update:hiddenLineNames with that name removed', async () => {
  const line: HorizontalLine = {
    name: 'scalar_of(warning,rrd_metric(h/svc/util))',
    title: 'Warning',
    value: 80,
    unit: LINE_UNIT,
    color: '#ffaa00'
  }
  const { emitted } = render(GraphLegend, {
    props: {
      metrics: [CPU],
      horizontalLines: [line],
      hiddenLineNames: ['scalar_of(warning,rrd_metric(h/svc/util))']
    }
  })
  const warningRow = screen.getByText('Warning').closest('tr')!
  await fireEvent.click(warningRow.querySelector('button')!)
  expect(emitted()['update:hiddenLineNames']).toEqual([[[]]])
})

test('lists lines above the areas they overlay, both in reverse draw order', () => {
  const firstArea = makeMetricWithStack('b', 'B', 's1')
  const secondArea = makeMetricWithStack('c', 'C', 's1')
  const thirdArea = makeMetricWithStack('d', 'D', 's1')
  const fourthArea = makeMetricWithStack('f', 'F', 's2')
  const fifthArea = makeMetricWithStack('g', 'G', 's2')
  const firstLine = makeMetricWithStack('a', 'A', null)
  const secondLine = makeMetricWithStack('e', 'E', null)

  const { container } = render(GraphLegend, {
    props: {
      metrics: [firstArea, secondArea, thirdArea, fourthArea, fifthArea, firstLine, secondLine]
    }
  })

  expect(legendRowTitles(container)).toEqual(['E', 'A', 'G', 'F', 'D', 'C', 'B'])
})

test('lists mirrored series below the upward ones, reading the lower half downwards', () => {
  const upperArea = makeMetricWithStack('upper-1', 'Upper 1', 'stack-0')
  const upperAreaOnTop = makeMetricWithStack('upper-2', 'Upper 2', 'stack-0')
  const lowerArea = makeMirroredMetric('lower-1', 'Lower 1', 'stack-1')
  const lowerAreaBelow = makeMirroredMetric('lower-2', 'Lower 2', 'stack-1')
  const upperLine = makeMetricWithStack('upper-sum', 'Upper sum', null)
  const lowerLine = makeMirroredMetric('lower-sum', 'Lower sum', null)

  const { container } = render(GraphLegend, {
    props: {
      metrics: [upperArea, upperAreaOnTop, lowerArea, lowerAreaBelow, upperLine, lowerLine]
    }
  })

  expect(legendRowTitles(container)).toEqual([
    'Upper sum',
    'Upper 2',
    'Upper 1',
    'Lower 1',
    'Lower 2',
    'Lower sum'
  ])
})

test('lists the CPU utilization line above its stack, as Checkmk 2.5 does', () => {
  const metrics = [
    makeMetricWithStack('user', 'User', 'stack-0'),
    makeMetricWithStack('system', 'System', 'stack-0'),
    makeMetricWithStack('io_wait', 'I/O-wait', 'stack-0'),
    makeMetricWithStack('cpu_util_steal', 'Steal', 'stack-0'),
    makeMetricWithStack('util', 'CPU utilization', null)
  ]

  const { container } = render(GraphLegend, { props: { metrics } })

  expect(legendRowTitles(container)).toEqual([
    'CPU utilization',
    'Steal',
    'I/O-wait',
    'System',
    'User'
  ])
})

test('lists a stack top-to-bottom in the same order computeStackedSeries draws it bottom-to-top', () => {
  const first = makeMetricWithStack('first', 'First', 's1')
  const second = makeMetricWithStack('second', 'Second', 's1')
  const third = makeMetricWithStack('third', 'Third', 's1')
  const metrics = [first, second, third]
  const buckets = metrics.map(() => [makeBucket(1)])

  const series = computeStackedSeries(metrics, buckets)
  const topOf = (candidate: StackedSeries): number =>
    candidate.kind === 'area-stacked' ? candidate.columns[0]!.vertices[0]!.upper : -Infinity
  const topmostIndex = series.reduce(
    (topIdx, current, idx) => (topOf(current) > topOf(series[topIdx]!) ? idx : topIdx),
    0
  )
  const topmostTitle = metrics[topmostIndex]!.metadata.title

  const { container } = render(GraphLegend, { props: { metrics } })
  const firstRowTitle = container.querySelector('.graphing-graph-legend__name')!.textContent?.trim()

  expect(firstRowTitle).toBe(topmostTitle)
})

test('clicking "hide all" emits update:hiddenMetricNames with every metric name', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], hiddenMetricNames: [] }
  })
  await fireEvent.click(screen.getByRole('button', { name: /hide all/i }))
  expect(emitted()['update:hiddenMetricNames']).toEqual([[['cpu', 'mem']]])
})

test('clicking "show all" when every metric is already hidden emits update:hiddenMetricNames with an empty list', async () => {
  const { emitted } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], hiddenMetricNames: ['cpu', 'mem'] }
  })
  await fireEvent.click(screen.getByRole('button', { name: /show all/i }))
  expect(emitted()['update:hiddenMetricNames']).toEqual([[[]]])
})

test('header, metric rows and threshold lines share one table, so their columns stay aligned', () => {
  const { container } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], horizontalLines: [WARN_LINE] }
  })

  const tables = container.querySelectorAll('table')
  expect(tables).toHaveLength(1)
  const table = tables[0]!
  expect(table.querySelector('thead')).toContainElement(screen.getByText(/metrics are visible/))
  expect(table.querySelector('tbody')).toContainElement(screen.getByText('CPU'))
  expect(table.querySelector('tfoot')).toContainElement(screen.getByText('Warning'))
})

test('metric and threshold titles carry their full text as tooltip, for when they are ellipsised', () => {
  render(GraphLegend, { props: { metrics: [CPU], horizontalLines: [WARN_LINE] } })

  expect(screen.getByText('CPU')).toHaveAttribute('title', 'CPU')
  expect(screen.getByText('Warning')).toHaveAttribute('title', 'Warning')
})

function legendScrollMaxHeightPx(container: Element): number {
  const scroller = container.querySelector<HTMLElement>('.graphing-graph-legend__scroll')
  return Number.parseInt(scroller!.style.maxHeight, 10)
}

function legendHeightVariablesPx(container: Element): {
  header: number
  row: number
  dividerGap: number
} {
  const root = container.querySelector<HTMLElement>('.graphing-graph-legend')!
  return {
    header: Number.parseInt(root.style.getPropertyValue('--legend-header-height'), 10),
    row: Number.parseInt(root.style.getPropertyValue('--legend-row-height'), 10),
    dividerGap: Number.parseInt(root.style.getPropertyValue('--legend-divider-gap'), 10)
  }
}

test('caps the legend at its header plus seven rows by default', () => {
  const { container } = render(GraphLegend, { props: { metrics: [CPU, MEM] } })
  expect(container.querySelector('.graphing-graph-legend--fill')).not.toBeInTheDocument()

  const { header, row } = legendHeightVariablesPx(container)
  expect(legendScrollMaxHeightPx(container)).toBe(header + 7 * row)
})

test('the header, row and divider heights the cap is derived from reach the stylesheet', () => {
  const { container } = render(GraphLegend, { props: { metrics: [CPU, MEM] } })

  // The header and the rows take their heights from the same constants the cap sums up. Were
  // they to drift apart, the cap would stop landing on a row boundary.
  const root = container.querySelector<HTMLElement>('.graphing-graph-legend')!
  expect(root.style.getPropertyValue('--legend-row-height')).toBe('24px')
  expect(root.style.getPropertyValue('--legend-header-height')).toBe('52px')
  expect(root.style.getPropertyValue('--legend-divider-gap')).toBe('12px')
})

test('threshold lines eat into the same seven-item budget, adding only their divider', () => {
  const withoutLines = render(GraphLegend, { props: { metrics: [CPU, MEM] } })
  const withLines = render(GraphLegend, {
    props: { metrics: [CPU, MEM], horizontalLines: [WARN_LINE, CRIT_LINE] }
  })

  const { dividerGap } = legendHeightVariablesPx(withLines.container)
  expect(legendScrollMaxHeightPx(withLines.container)).toBe(
    legendScrollMaxHeightPx(withoutLines.container) + 2 * dividerGap
  )
})

test('the metric rows keep room for one row even when thresholds outnumber the budget', () => {
  const manyLines = Array.from({ length: 9 }, (_, i) => ({ ...WARN_LINE, name: `Line ${i}` }))
  const { container } = render(GraphLegend, {
    props: { metrics: [CPU, MEM], horizontalLines: manyLines }
  })

  const { header, row, dividerGap } = legendHeightVariablesPx(container)
  expect(legendScrollMaxHeightPx(container)).toBe(
    header + (manyLines.length + 1) * row + 2 * dividerGap
  )
})

test('fillHeight applies the fill modifier and lifts the height cap', () => {
  const { container } = render(GraphLegend, { props: { metrics: [CPU, MEM], fillHeight: true } })
  expect(container.querySelector('.graphing-graph-legend--fill')).toBeInTheDocument()
  const scroll = container.querySelector<HTMLElement>('.graphing-graph-legend__scroll')!
  expect(scroll.style.maxHeight).toBe('none')
})

test('a metric without attributes offers nothing to expand', () => {
  render(GraphLegend, { props: { metrics: [CPU] } })
  expect(screen.queryByRole('button', { name: /toggle attributes/i })).not.toBeInTheDocument()
})

test('clicking an OpenTelemetry metrics title lists its attributes by name, value and kind', async () => {
  render(GraphLegend, { props: { metrics: [REQUESTS] } })

  await fireEvent.click(screen.getByText('Requests'))

  expect(screen.getByText('Attribute name')).toBeInTheDocument()
  expect(screen.getByText('Attribute value')).toBeInTheDocument()
  expect(screen.getByText('Attribute kind')).toBeInTheDocument()

  const archRow = screen.getByText('host.arch').closest('tr')!
  expect(archRow).toHaveTextContent('x64')
  expect(archRow).toHaveTextContent('Resource')

  const statusRow = screen.getByText('status').closest('tr')!
  expect(statusRow).toHaveTextContent('304')
  expect(statusRow).toHaveTextContent('Data point')
})

test('collapsing an OpenTelemetry metrics entry hides its attributes again', async () => {
  render(GraphLegend, { props: { metrics: [REQUESTS] } })
  const toggle = screen.getByRole('button', { name: 'Toggle attributes of Requests' })

  await fireEvent.click(toggle)
  expect(screen.getByText('host.arch')).toBeInTheDocument()

  await fireEvent.click(toggle)
  expect(screen.queryByText('host.arch')).not.toBeInTheDocument()
})

test('a metric that loses its attributes while expanded leaves no table behind', async () => {
  const { rerender } = render(GraphLegend, { props: { metrics: [REQUESTS] } })
  await fireEvent.click(screen.getByRole('button', { name: 'Toggle attributes of Requests' }))
  expect(screen.getByText('host.arch')).toBeInTheDocument()

  await rerender({
    metrics: [{ ...REQUESTS, metadata: { ...REQUESTS.metadata, attributes: [] } }]
  })

  // Else a header-only table remains, with no toggle left to close it.
  expect(screen.queryByText('Attribute name')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /toggle attributes/i })).not.toBeInTheDocument()
})

test('expanding one entry leaves the others collapsed', async () => {
  const errors: Metric = {
    ...REQUESTS,
    metadata: { ...REQUESTS.metadata, name: 'errors', title: 'Errors' }
  }
  render(GraphLegend, { props: { metrics: [REQUESTS, errors] } })

  await fireEvent.click(screen.getByRole('button', { name: 'Toggle attributes of Requests' }))

  expect(screen.getAllByText('host.arch')).toHaveLength(1)
})

/** What "Settings > Unit > Custom > Notation: IEC" enforces on a byte graph. */
const IEC_BYTES: Metric['metadata']['unit'] = {
  notation: 'iec',
  symbol: 'B',
  precision: { type: 'auto', digits: 2 },
  convertible: false
}

/** Reads '32 MiB' in IEC. */
const MEBIBYTES_32 = 33_554_432

test('metric stats render in the axis unit the graph names', () => {
  const used = makeMetric('mem_used', 'Used', [MEBIBYTES_32])

  render(GraphLegend, { props: { metrics: [used], axisUnit: IEC_BYTES } })

  expect(screen.getByText('Used').closest('tr')!).toHaveTextContent('32 MiB')
})

test('a horizontal line renders in the axis unit the graph names', () => {
  const line: HorizontalLine = { ...WARN_LINE, value: MEBIBYTES_32 }

  render(GraphLegend, {
    props: { metrics: [CPU], horizontalLines: [line], axisUnit: IEC_BYTES }
  })

  expect(screen.getByText('Warning').closest('tr')!).toHaveTextContent('32 MiB')
})

const PIN_AT_SECOND_SAMPLE = { time: localUnixSeconds(2026, 11, 30, 16, 15), index: 1 }

describe('the pin column', () => {
  function cellsOf(title: string): string[] {
    const row = screen.getByText(title).closest('tr')!
    return [...row.querySelectorAll('td')].map((cell) => cell.textContent!.trim())
  }

  test('is headed by the pin time, with the date and time in its title', () => {
    render(GraphLegend, { props: { metrics: [CPU], pinnedSample: PIN_AT_SECOND_SAMPLE } })

    const header = screen.getByRole('columnheader', { name: 'Pinned: 2026-11-30 16:15' })
    expect(header.textContent!.trim()).toBe('16:15')
    expect(header).toHaveAttribute('title', 'Pinned: 2026-11-30 16:15')
  })

  test('shows each metric at the pinned sample, after the last value', () => {
    render(GraphLegend, { props: { metrics: [CPU, MEM], pinnedSample: PIN_AT_SECOND_SAMPLE } })

    expect(cellsOf('CPU').slice(-2)).toEqual(['30', '20'])
    expect(cellsOf('Memory').slice(-2)).toEqual(['300', '200'])
  })

  test('shows n/a where the pinned sample holds no value', () => {
    const gap = makeMetric('gap', 'Gap', [10, null, 30])
    render(GraphLegend, { props: { metrics: [gap], pinnedSample: PIN_AT_SECOND_SAMPLE } })

    expect(cellsOf('Gap').at(-1)).toBe('n/a')
  })

  test('keeps the threshold value under the last value and leaves the pin cell empty', () => {
    render(GraphLegend, {
      props: { metrics: [CPU], horizontalLines: [WARN_LINE], pinnedSample: PIN_AT_SECOND_SAMPLE }
    })

    const [lastCell, pinCell] = cellsOf('Warning').slice(-2)
    expect(lastCell).toMatch(/80\s*%/)
    expect(pinCell).toBe('')
  })

  test('is absent without a pinned sample', () => {
    render(GraphLegend, { props: { metrics: [CPU] } })

    expect(screen.queryByRole('columnheader', { name: /^Pinned:/ })).toBeNull()
    expect(cellsOf('CPU')).toHaveLength(6)
  })

  test('its remove button asks to remove the pin', async () => {
    const { emitted } = render(GraphLegend, {
      props: { metrics: [CPU], pinnedSample: PIN_AT_SECOND_SAMPLE }
    })

    await fireEvent.click(screen.getByRole('button', { name: 'Remove pin' }))

    expect(emitted()['removePin']).toEqual([[]])
  })

  // The remove button goes away with its column, which would drop the focus to the page.
  test('removing the pin moves the focus to the metric count', async () => {
    render(GraphLegend, { props: { metrics: [CPU], pinnedSample: PIN_AT_SECOND_SAMPLE } })

    await fireEvent.click(screen.getByRole('button', { name: 'Remove pin' }))

    expect(screen.getByRole('button', { name: /1 metric is visible/ })).toHaveFocus()
  })
})

describe('the pinned date row', () => {
  function pinnedDateRow(container: Element): Element | null {
    return container.querySelector('.graphing-graph-legend__pinned-date')
  }

  test('shows the date of the pin above the table', () => {
    render(GraphLegend, {
      props: { metrics: [CPU], pinnedDateRow: true, pinnedSample: PIN_AT_SECOND_SAMPLE }
    })

    expect(screen.getByText('Pinned date: 2026-11-30')).toBeInTheDocument()
  })

  test('keeps its room without a pin, so the table does not move when a pin is set', () => {
    const { container } = render(GraphLegend, { props: { metrics: [CPU], pinnedDateRow: true } })

    expect(pinnedDateRow(container)).toBeInTheDocument()
    expect(pinnedDateRow(container)).toBeEmptyDOMElement()
  })

  test('is left to the host unless asked for', () => {
    const { container } = render(GraphLegend, {
      props: { metrics: [CPU], pinnedSample: PIN_AT_SECOND_SAMPLE }
    })

    expect(pinnedDateRow(container)).toBeNull()
  })
})
