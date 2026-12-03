/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { userEvent } from '@testing-library/user-event'
import { cleanup, render, screen } from '@testing-library/vue'
import type { AttributeFilter } from 'cmk-shared-typing/typescript/attribute_filter'
import type { DcdTelemetryMetricsFilter } from 'cmk-shared-typing/typescript/vue_formspec_components'
import { useMswServer } from 'cmk-ui-library/vitest.msw'

import FormDCDTelemetryMetricsFilter from '@/telemetry-metrics/FormDCDTelemetryMetricsFilter.vue'

import { restAutocompleter } from '@tests/lib/autocompleters'

useMswServer(restAutocompleter(() => []))

afterEach(() => {
  cleanup()
})

const SPEC: DcdTelemetryMetricsFilter = {
  type: 'dcd_telemetry_metrics_filter',
  title: 'Select telemetry data for host creation',
  help: '',
  validators: []
}

function renderFilter(attributeFilter: AttributeFilter): void {
  render(FormDCDTelemetryMetricsFilter, {
    props: {
      spec: SPEC,
      backendValidation: [],
      data: { ...SPEC, attribute_filter: attributeFilter }
    }
  })
}

test('the connection filter keeps OR groups', () => {
  renderFilter({
    type: 'or',
    disjuncts: [
      { type: 'equals', key: { kind: 'resource', name: 'service.name' }, value: 'web' },
      { type: 'equals', key: { kind: 'resource', name: 'service.name' }, value: 'db' }
    ]
  })

  screen.getByRole('button', { name: 'Toggle connector, currently OR' })
})

test('a condition of the connection filter can use other operators than "is"', async () => {
  renderFilter({
    type: 'starts_with',
    key: { kind: 'resource', name: 'service.name' },
    value: 'front'
  })

  await userEvent.click(
    screen.getByRole('button', {
      name: 'Edit condition: [Resource] service.name starts with front'
    })
  )

  await screen.findByRole('combobox', { name: 'Attribute operator' })
})
