/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fromDate } from '@internationalized/date'
import { render, screen, waitFor } from '@testing-library/vue'
import { restApiHttp } from 'cmk-ui-library/vitest.msw'
import {
  resizeObserverReporting,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { describe, expect, it } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import DashboardContentSingleMetric from '@/dashboard/components/DashboardContent/figures/DashboardContentSingleMetric.vue'
import type { ContentProps } from '@/dashboard/components/DashboardContent/types'
import { useProvideDrillDownSource } from '@/dashboard/composables/useDrillDownSource'
import type { ComputedSingleMetric, SingleMetricContent } from '@/dashboard/types/widget'

import { useComputeWidgetEndpoint } from '@tests/dashboard/computeWidgetEndpoint'
import { makeContentProps } from '@tests/dashboard/contentProps'

const OTHER_RANGE = {
  from: fromDate(new Date('2026-01-02T00:00:00Z'), 'UTC'),
  to: fromDate(new Date('2026-01-02T01:00:00Z'), 'UTC')
}

const HOST_FILTER = { host: { host: 'myhost' } }

function singleMetric(overrides: Partial<ComputedSingleMetric> = {}): ComputedSingleMetric {
  return {
    value: '801.84',
    unit: 'GB',
    unit_format: {
      notation: 'si',
      symbol: 'B',
      precision: { type: 'auto', digits: 2 },
      convertible: false
    },
    color: '#3CC2FF',
    series: [
      { timestamp: 0, value: 10 },
      { timestamp: 60, value: 20 },
      { timestamp: 120, value: 15 },
      { timestamp: 180, value: 30 }
    ],
    stale: false,
    links: [
      {
        title: 'Service',
        location: { type: 'views', name: 'service' },
        include_context: false,
        include_time_range: false,
        show_filter_form: false,
        show_filters_and_time_range: true
      }
    ],
    link_properties: {
      links: [
        {
          siteopt: { status: 'encoded', variables: { site: 'heute' } },
          host: { status: 'encoded', variables: { host: 'myhost' } },
          service: { status: 'encoded', variables: { service: 'CPU load' } }
        }
      ]
    },
    state: null,
    range_limits: null,
    range: null,
    ...overrides
  }
}

const CURRENT_VALUE: SingleMetricContent = {
  type: 'single_metric',
  metric: 'load1',
  time_range: 'current',
  display_range: 'automatic',
  show_display_range_limits: false,
  show_delta: true
}

const FOLLOWS_DASHBOARD: SingleMetricContent = {
  ...CURRENT_VALUE,
  time_range: { type: 'window', window: 'dashboard', consolidation: 'average' }
}

const FIXED_WINDOW: SingleMetricContent = {
  ...CURRENT_VALUE,
  time_range: {
    type: 'window',
    window: { type: 'predefined', value: 'last_4_hours' },
    consolidation: 'average'
  }
}

const endpoint = useComputeWidgetEndpoint(
  restApiHttp.post,
  '/domain-types/dashboard/actions/compute-single-metric/invoke',
  singleMetric()
)
useFakeResizeObserver(resizeObserverReporting(400, 200))

async function renderWidget(
  props: ContentProps<SingleMetricContent> = makeContentProps(CURRENT_VALUE)
) {
  const rendered = render(DashboardContentSingleMetric, { props })
  await screen.findByText('801.84')
  return rendered
}

describe('DashboardContentSingleMetric', () => {
  it('requests the explicit widget with the dashboard time range', async () => {
    await renderWidget()

    expect(endpoint.requests).toEqual([
      {
        source: { type: 'explicit', content: CURRENT_VALUE, context: {} },
        time_range: { start: '2026-01-01T00:00:00.000Z', end: '2026-01-01T01:00:00.000Z' }
      }
    ])
  })

  it('shows the value and its unit as delivered by the backend', async () => {
    const { container } = await renderWidget()

    expect(container.querySelector('.db-cmk-kpi-stat-card__value')).toHaveTextContent('801.84')
    expect(container.querySelector('.db-cmk-kpi-stat-card__unit')).toHaveTextContent('GB')
  })

  it('takes the metric color as the accent color', async () => {
    const { container } = await renderWidget()

    expect(
      container
        .querySelector<HTMLElement>('.db-cmk-kpi-stat-card')
        ?.style.getPropertyValue('--accent-color')
    ).toBe('#3CC2FF')
  })

  it('links the value to the resolved link with its native key', async () => {
    const { container } = await renderWidget()

    expect(container.querySelector('a')).toHaveAttribute(
      'href',
      'view.py?view_name=service&site=heute&host=myhost&service=CPU+load&filled_in=filter&_show_filter_form=0&_dashboard_link=1'
    )
  })

  it('names the dashboard its link leaves', async () => {
    const props = makeContentProps(CURRENT_VALUE)
    const dashboard = defineComponent({
      setup() {
        useProvideDrillDownSource(ref('Overview'))
        return () => h(DashboardContentSingleMetric, props)
      }
    })
    const { container } = render(dashboard)
    await screen.findByText('801.84')

    expect(container.querySelector('a')).toHaveAttribute(
      'href',
      expect.stringContaining('_drilled_from=Overview')
    )
  })

  it('does not link the value without a resolved link', async () => {
    endpoint.answerInThisTest(singleMetric({ links: [], link_properties: { links: [] } }))

    const { container } = await renderWidget()

    expect(container.querySelector('a')).toBeNull()
  })

  it('shows the service state when the backend reports one', async () => {
    endpoint.answerInThisTest(singleMetric({ state: { severity: 'warn', tint_background: true } }))

    const { container } = await renderWidget()

    expect(container.querySelector('.db-cmk-kpi-stat-card__state')).toHaveTextContent('WARN')
    expect(container.querySelector('.db-cmk-kpi-stat-card')).toHaveClass(
      'db-cmk-kpi-stat-card--tinted'
    )
  })

  it('labels the range ends when the backend reports them', async () => {
    endpoint.answerInThisTest(
      singleMetric({ range_limits: { minimum: '0 B', maximum: '1.00 TB' } })
    )

    const { container } = await renderWidget()

    expect(container.querySelector('.db-cmk-kpi-stat-card__range--minimum')).toHaveTextContent(
      '0 B'
    )
    expect(container.querySelector('.db-cmk-kpi-stat-card__range--maximum')).toHaveTextContent(
      '1.00 TB'
    )
  })

  it('scales the comparison value like the value itself', async () => {
    endpoint.answerInThisTest(
      singleMetric({
        series: [
          { timestamp: 0, value: 1_000_000 },
          { timestamp: 60, value: 3_000_000 },
          { timestamp: 120, value: 2_000_000 },
          { timestamp: 180, value: 4_000_000 }
        ]
      })
    )

    const { container } = await renderWidget()

    expect(container.querySelector('.db-cmk-kpi-stat-card__delta-comparison')).toHaveTextContent(
      'vs. 2 MB avg.'
    )
  })

  it('gives the whole widget to the value for the current value alone', async () => {
    endpoint.answerInThisTest(singleMetric({ series: [] }))

    const { container } = await renderWidget()

    expect(container.querySelector('.db-kpi-spark-line')).toBeNull()
    expect(container.querySelector('.db-cmk-kpi-stat-card')).toHaveClass(
      'db-cmk-kpi-stat-card--value-only'
    )
  })

  it('fetches again when the dashboard range changes and the widget follows it', async () => {
    const { rerender } = await renderWidget(makeContentProps(FOLLOWS_DASHBOARD))

    await rerender(makeContentProps(FOLLOWS_DASHBOARD, { range: OTHER_RANGE }))

    await waitFor(() =>
      expect(endpoint.requests.map((request) => request.time_range)).toEqual([
        { start: '2026-01-01T00:00:00.000Z', end: '2026-01-01T01:00:00.000Z' },
        { start: '2026-01-02T00:00:00.000Z', end: '2026-01-02T01:00:00.000Z' }
      ])
    )
  })

  it('does not fetch again when the dashboard range changes under a fixed window', async () => {
    const { rerender } = await renderWidget(makeContentProps(FIXED_WINDOW))

    await rerender(makeContentProps(FIXED_WINDOW, { range: OTHER_RANGE }))
    // A separate rerender, so that a wrong fetch for the range change comes before this one.
    await rerender(
      makeContentProps(FIXED_WINDOW, {
        range: OTHER_RANGE,
        effective_filter_context: { uses_infos: [], filters: HOST_FILTER, restricted_to_single: [] }
      })
    )

    await waitFor(() =>
      expect(endpoint.requests.map((request) => request.source)).toEqual([
        { type: 'explicit', content: FIXED_WINDOW, context: {} },
        { type: 'explicit', content: FIXED_WINDOW, context: HOST_FILTER }
      ])
    )
  })
})
