/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
import { describe, expect, it } from 'vitest'

import AutocompleteMonitoredMetrics from '@/dashboard/components/Wizard/components/autocompleters/AutocompleteMonitoredMetrics.vue'
import { useMetric } from '@/dashboard/components/Wizard/wizards/metrics/stage1/MetricSelector/useMetric'

import { restAutocompleter } from '@tests/lib/autocompleters'

useMswServer(
  restAutocompleter(({ value }) =>
    value === '' ? [['util', 'CPU utilization']] : new Promise<never>(() => {})
  )
)

const selectTheMetric = async (handler: ReturnType<typeof useMetric>): Promise<void> => {
  render(AutocompleteMonitoredMetrics, {
    props: {
      context: {},
      serviceMetrics: handler.metric.value,
      'onUpdate:serviceMetrics': (value: typeof handler.metric.value) => {
        handler.metric.value = value
      }
    }
  })

  await userEvent.click(screen.getByRole('combobox'))
  await userEvent.click(await screen.findByRole('option', { name: /CPU utilization/ }))
}

describe('AutocompleteMonitoredMetrics', () => {
  it('validates the selected metric before its label lookup resolves', async () => {
    const handler = useMetric()

    await selectTheMetric(handler)

    expect(handler.validate()).toBe(true)
  })

  it('shows no validation error for a metric whose label lookup is still pending', async () => {
    const handler = useMetric()

    await selectTheMetric(handler)
    handler.validate()

    expect(handler.metricValidationError.value).toBe(false)
  })
})
