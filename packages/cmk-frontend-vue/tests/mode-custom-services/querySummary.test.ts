/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, test } from 'vitest'

import { querySummary } from '@/mode-custom-services/querySummary'
import { type ServiceModel, emptyService } from '@/mode-custom-services/types'

function model(overrides: Partial<ServiceModel> = {}): ServiceModel {
  return { ...emptyService(), metricName: 'http.server.duration', ...overrides }
}

describe('querySummary', () => {
  test('names the metric and its consolidation', () => {
    expect(querySummary(model())).toEqual([
      { label: 'Metric', value: 'http.server.duration' },
      { label: 'Consolidation', value: 'Gauge: last 5 m' }
    ])
  })

  test('names the attribute filter after the metric', () => {
    const lines = querySummary(
      model({
        attributeFilter: {
          type: 'equals',
          key: { kind: 'resource', name: 'service.name' },
          value: 'cart'
        }
      })
    )

    expect(lines[1]).toEqual({ label: 'Attributes', value: '[Resource] service.name is cart' })
  })

  test('words the attribute conditions like the filter editor', () => {
    const lines = querySummary(
      model({
        attributeFilter: {
          type: 'or',
          disjuncts: [
            { type: 'exists', key: { kind: 'resource', name: 'k8s.pod.name' } },
            {
              type: 'and',
              conjuncts: [
                { type: 'regex', key: { kind: 'data_point', name: 'http.route' }, value: '/api.*' },
                {
                  type: 'not',
                  condition: {
                    type: 'starts_with',
                    key: { kind: 'resource', name: 'service.name' },
                    value: 'test'
                  }
                }
              ]
            }
          ]
        }
      })
    )

    expect(lines[1]).toEqual({
      label: 'Attributes',
      value:
        '[Resource] k8s.pod.name exists OR [Data point] http.route matches regex /api.* AND [Resource] service.name does not start with test'
    })
  })

  test('leaves out an attribute filter that matches every series', () => {
    const lines = querySummary(model({ attributeFilter: { type: 'and', conjuncts: [] } }))

    expect(lines.map((line) => line.label)).toEqual(['Metric', 'Consolidation'])
  })

  test('names the grouping last', () => {
    const lines = querySummary(
      model({
        aggregator: {
          stages: [
            {
              aggregate_by: [{ kind: 'data_point', name: 'http.route' }],
              aggregation_fn: { type: 'scalar', name: 'avg' }
            }
          ]
        }
      })
    )

    expect(lines.at(-1)).toEqual({ label: 'Grouping', value: 'avg by [Data point] http.route' })
  })

  test('names the percentile of a preserving histogram consolidation', () => {
    const lines = querySummary(
      model({
        consolidation: {
          type: 'histogram',
          function: 'histogram_preserve_quantile',
          lookback_seconds: 300,
          percentile: 95,
          group_by: []
        }
      })
    )

    expect(lines.at(-1)).toEqual({
      label: 'Grouping',
      value: 'p95 by nothing, combine all series into one'
    })
  })

  test('names the further aggregations after the grouping', () => {
    const lines = querySummary(
      model({
        consolidation: {
          type: 'histogram',
          function: 'histogram_preserve_quantile',
          lookback_seconds: 300,
          percentile: 95,
          group_by: [{ kind: 'resource', key: 'k8s.pod.name' }]
        },
        aggregator: {
          stages: [
            {
              aggregate_by: [{ kind: 'resource', name: 'k8s.namespace.name' }],
              aggregation_fn: { type: 'scalar', name: 'max' }
            }
          ]
        }
      })
    )

    expect(lines.at(-1)).toEqual({
      label: 'Grouping',
      value: 'p95 by [Resource] k8s.pod.name, then max by [Resource] k8s.namespace.name'
    })
  })
})
