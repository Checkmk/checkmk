/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen } from '@testing-library/vue'
import { describe, expect, test } from 'vitest'

import type {
  HoverSample,
  HoverState
} from '@/graphing/components/TimeSeriesGraph/interaction/hover'
import GraphTooltip from '@/graphing/components/TimeSeriesGraph/overlay/GraphTooltip.vue'

function makeSample(overrides: Partial<HoverSample>): HoverSample {
  return {
    metricName: 'cpu',
    label: 'CPU',
    color: '#ff0000',
    formattedValue: '42 %',
    attributes: [],
    perService: false,
    drawnPoint: { x: 5, y: 10 },
    snapTime: 1000,
    isClosest: false,
    ...overrides
  }
}

const BACKEND_ATTRIBUTES: HoverSample['attributes'] = [
  { kind: 'resource', name: 'host.arch', value: 'x64' },
  { kind: 'data_point', name: 'status', value: '304' }
]

function makeHoverState(overrides: Partial<HoverState>): HoverState {
  return {
    cursorX: 5,
    cursorY: 5,
    clientX: 105,
    clientY: 205,
    snapX: 5,
    snapTime: 1000,
    snapInterval: null,
    metricTitle: null,
    samples: [makeSample({})],
    ...overrides
  }
}

function renderGraphTooltip(hoverState: HoverState | null): ReturnType<typeof render> {
  return render(GraphTooltip, { props: { hoverState } })
}

describe('GraphTooltip', () => {
  test('renders one sample per metric with label and formatted value', () => {
    renderGraphTooltip(
      makeHoverState({
        samples: [
          makeSample({ metricName: 'cpu', label: 'CPU', formattedValue: '42 %' }),
          makeSample({ metricName: 'mem', label: 'Memory', formattedValue: '1.5 GB' })
        ]
      })
    )

    expect(screen.getByText('CPU')).toBeInTheDocument()
    expect(screen.getByText('42 %')).toBeInTheDocument()
    expect(screen.getByText('Memory')).toBeInTheDocument()
    expect(screen.getByText('1.5 GB')).toBeInTheDocument()
  })

  test('marks only the closest sample with the emphasis class', () => {
    renderGraphTooltip(
      makeHoverState({
        samples: [
          makeSample({ metricName: 'cpu', label: 'CPU', isClosest: false }),
          makeSample({ metricName: 'mem', label: 'Memory', isClosest: true })
        ]
      })
    )

    const emphasized = document.querySelectorAll('.graphing-graph-tooltip__row--is-closest')
    expect(emphasized).toHaveLength(1)
    expect(emphasized[0]!.textContent).toContain('Memory')
  })

  test('shows the snap time as weekday, ISO date and 24h clock time', () => {
    renderGraphTooltip(makeHoverState({ snapTime: 1781526896 }))

    expect(screen.getByText(/, \d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}/)).toBeInTheDocument()
  })

  test('shows a bin as its start and the clock time of its end', () => {
    const start = 1781524800
    const end = start + 3600

    renderGraphTooltip(makeHoverState({ snapTime: start + 1800, snapInterval: { start, end } }))

    expect(screen.getByText(/, \d{4}-\d{2}-\d{2}\s+\d{2}:00:00 – \d{2}:00:00$/)).toBeInTheDocument()
  })

  test('shows a bin that ends on another day with both dates', () => {
    const start = 1781526000
    const end = start + 2 * 86_400

    renderGraphTooltip(makeHoverState({ snapTime: start, snapInterval: { start, end } }))

    expect(screen.getByText(/\d{4}-\d{2}-\d{2}.* – .*\d{4}-\d{2}-\d{2}/)).toBeInTheDocument()
  })

  test('keeps its scoped style on the content inside the shared tooltip', () => {
    renderGraphTooltip(makeHoverState({}))

    const tooltip = document.querySelector<HTMLElement>('.graphing-graph-tooltip')
    const attributeNames = Array.from(tooltip!.attributes).map((attribute) => attribute.name)
    expect(attributeNames.some((name) => name.startsWith('data-v-'))).toBe(true)
  })

  test("lists the hovered line's attributes grouped by kind", () => {
    renderGraphTooltip(
      makeHoverState({
        samples: [makeSample({ isClosest: true, attributes: BACKEND_ATTRIBUTES })]
      })
    )

    expect(screen.getByText('Resource attributes')).toBeInTheDocument()
    expect(screen.getByText('host.arch')).toBeInTheDocument()
    expect(screen.getByText('x64')).toBeInTheDocument()
    expect(screen.getByText('Data point attributes')).toBeInTheDocument()
    expect(screen.getByText('status')).toBeInTheDocument()
    expect(screen.getByText('304')).toBeInTheDocument()
    expect(screen.queryByText('Scope attributes')).not.toBeInTheDocument()
  })

  test('lists the attributes of the hovered line only, not of every line under the cursor', () => {
    renderGraphTooltip(
      makeHoverState({
        samples: [
          makeSample({ metricName: 'cpu', label: 'CPU', isClosest: true, attributes: [] }),
          makeSample({
            metricName: 'mem',
            label: 'Memory',
            isClosest: false,
            attributes: BACKEND_ATTRIBUTES
          })
        ]
      })
    )

    expect(screen.getByText('Memory')).toBeInTheDocument()
    expect(screen.queryByText('host.arch')).not.toBeInTheDocument()
  })

  test('an RRD line adds no attribute block at all', () => {
    renderGraphTooltip(
      makeHoverState({ samples: [makeSample({ isClosest: true, attributes: [] })] })
    )

    expect(document.querySelector('.graphing-graph-tooltip__attributes')).toBeNull()
  })

  test('renders nothing without a hover state', () => {
    renderGraphTooltip(null)

    expect(document.querySelector('.graphing-graph-tooltip')).toBeNull()
  })

  test('names the metric in a top line when given its title', () => {
    renderGraphTooltip(makeHoverState({ metricTitle: 'Total execution time' }))

    expect(screen.getByText('Metric: Total execution time')).toBeInTheDocument()
  })

  test('does not name the metric in a top line when no title is given', () => {
    renderGraphTooltip(makeHoverState({}))

    expect(screen.queryByText(/^Metric:/)).not.toBeInTheDocument()
  })

  test('with a metric title, a horizontal separator sets the per-service rows apart from those above', () => {
    renderGraphTooltip(
      makeHoverState({
        metricTitle: 'Total execution time',
        samples: [
          makeSample({ metricName: 'mean', label: 'Mean' }),
          makeSample({ metricName: 'h0', label: 'h0 / svc', perService: true }),
          makeSample({ metricName: 'h1', label: 'h1 / svc', perService: true })
        ]
      })
    )

    const separator = document.querySelectorAll(
      '.graphing-graph-tooltip__rows .graphing-graph-tooltip__separator'
    )
    expect(separator).toHaveLength(1)
    expect(separator[0]!.nextElementSibling).toHaveTextContent('h0 / svc')
  })

  test('without a metric title, no line separates the rows', () => {
    renderGraphTooltip(
      makeHoverState({
        samples: [
          makeSample({ metricName: 'mean', label: 'Mean' }),
          makeSample({ metricName: 'h0', label: 'h0 / svc', perService: true })
        ]
      })
    )

    expect(document.querySelector('.graphing-graph-tooltip__separator')).toBeNull()
  })
})
