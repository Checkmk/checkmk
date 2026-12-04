/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, within } from '@testing-library/vue'

import ChooseTelemetryServices from '@/mode-otel/otel-configuration-steps/ChooseTelemetryServices.vue'

function renderStep(generic: boolean, red: boolean): void {
  render(ChooseTelemetryServices, { props: { generic, red, hostNameTemplate: '' } })
}

test('offers the host name template', () => {
  renderStep(true, true)

  expect(screen.getByRole('textbox', { name: /Host name template/ })).toBeInTheDocument()
})

test('offers generic and RED services, checked as given', () => {
  renderStep(true, false)

  expect(screen.getByRole('checkbox', { name: 'Generic services' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: 'RED services' })).not.toBeChecked()
})

test('does not offer Azure services', () => {
  renderStep(true, true)

  expect(screen.queryByRole('checkbox', { name: /Azure/ })).not.toBeInTheDocument()
})

test('groups the services under their own heading', () => {
  renderStep(true, true)

  expect(screen.getByRole('heading', { name: 'Telemetry services' })).toBeInTheDocument()
  expect(
    within(screen.getByRole('group', { name: 'Telemetry services' })).getAllByRole('checkbox')
  ).toHaveLength(2)
})

test('reports an unchecked service', async () => {
  const onUpdateRed = vi.fn()
  render(ChooseTelemetryServices, {
    props: { generic: true, red: true, hostNameTemplate: '', 'onUpdate:red': onUpdateRed }
  })

  await userEvent.click(screen.getByRole('checkbox', { name: 'RED services' }))

  expect(onUpdateRed).toHaveBeenCalledWith(false)
})

test('names the metric in the help on the generic services', async () => {
  renderStep(true, true)

  // The help buttons follow the order of the services; the generic services come first.
  await userEvent.click(screen.getAllByRole('button', { name: '?' })[0]!)

  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    "One service 'Metric name' for each metric"
  )
})
