/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { useProvideFilterDefinitions } from 'cmk-ui-library/components/filter'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import CreateCustomGraphWizard from '@/dashboard/components/Wizard/wizards/custom-graphs/CreateCustomGraphWizard.vue'
import { useProvideCustomGraphPermissions } from '@/dashboard/composables/useProvideCustomGraphPermissions'
import { useProvideDashboardConstants } from '@/dashboard/composables/useProvideDashboardConstants'
import { useProvideMissingRuntimeFiltersAction } from '@/dashboard/composables/useProvideMissingRuntimeFiltersAction'
import type { DashboardConstants } from '@/dashboard/types/dashboard'
import type { WidgetSpec } from '@/dashboard/types/widget'

import {
  graphTimeRangesHandler,
  useAnsweredRequestsAfterEach,
  useRequestLog,
  useRequestRecords,
  widgetAttributesHandler,
  widgetTitlesHandler
} from '@tests/dashboard/apiHandlers'
import { makeContentProps } from '@tests/dashboard/contentProps'

import { filterDefinitions } from '../../../../graphing/designer/fixtures'
import {
  customGraphCatalogHandler,
  customGraphCreationHandler,
  customGraphDataHandler,
  customGraphDiscoveryHandler,
  designerConfigHandler
} from './customGraphHandlers'

vi.mock('@/graphing/components/TimeSeriesGraph', () => ({
  default: { inheritAttrs: false, template: '<div data-testid="time-series-graph" />' }
}))

const CONSTANTS = {
  responsive_grid_breakpoints: {},
  widgets: {
    embedded_custom_graph: { filter_context: { restricted_to_single: [] } },
    custom_graph: { filter_context: { restricted_to_single: [] } }
  }
} as unknown as DashboardConstants

const RRD_SOURCE = {
  type: 'rrd_metric',
  id: 'A',
  title: 'CPU',
  line_type: 'line',
  mirrored: false,
  visible: true,
  color: '#28a2f3',
  host_name: 'my-host',
  service_name: 'CPU utilization',
  metric_name: 'util',
  consolidation: 'avg'
}

const STORED_WIDGET = {
  content: {
    type: 'embedded_custom_graph',
    definition: {
      data_sources: [RRD_SOURCE],
      graph_options: {
        unit: { type: 'first_entry_with_unit' },
        explicit_vertical_range: { type: 'auto' },
        omit_zero_metrics: false
      }
    },
    timerange: { type: 'graph', duration: 8 * 3600 },
    graph_render_options: {}
  },
  filter_context: { filters: {}, uses_infos: [] },
  general_settings: {
    title: { text: 'My graph', render_mode: 'with_background' },
    render_background: true
  }
} as unknown as WidgetSpec

const previews = useRequestRecords<components['schemas']['FetchCustomGraphData']>()
const discovered = useRequestRecords<components['schemas']['InlineCustomGraph']['definition']>()
const created = useRequestRecords<components['schemas']['CreateCustomGraph']>()

const server = useMswServer(
  designerConfigHandler(),
  graphTimeRangesHandler([
    { title: 'Last 4 hours', seconds: 4 * 3600 },
    { title: 'Last 8 hours', seconds: 8 * 3600 }
  ]),
  customGraphCatalogHandler([]),
  customGraphDataHandler(previews),
  customGraphDiscoveryHandler(discovered),
  customGraphCreationHandler(created),
  widgetTitlesHandler('Computed title'),
  widgetAttributesHandler()
)
const requests = useRequestLog(server)
useAnsweredRequestsAfterEach(server)

beforeEach(() => {
  // Suspense announces that it is experimental.
  vi.spyOn(console, 'info').mockImplementation(() => {})
})

function renderWizard(editWidgetSpec: WidgetSpec | null = null, mayEditCustomGraph = false) {
  const onAddWidget = vi.fn()
  const provider = defineComponent({
    setup() {
      useProvideFilterDefinitions({ definitions: filterDefinitions, groups: {} })
      useProvideDashboardConstants(CONSTANTS)
      useProvideCustomGraphPermissions({
        edit: mayEditCustomGraph,
        publish: { allUsers: false, contactGroups: false, sites: false },
        shareableContactGroups: [],
        shareableSites: []
      })
      useProvideMissingRuntimeFiltersAction(ref(true), () => {})
      return () =>
        h(
          'div',
          h(CreateCustomGraphWizard, {
            tick: 0,
            range: makeContentProps(null).range,
            dashboardKey: { name: 'main', owner: '' },
            contextFilters: {},
            editWidgetSpec,
            onAddWidget
          })
        )
    }
  })
  render(provider)
  return { onAddWidget }
}

async function gotoWidgetSettings(): Promise<void> {
  await screen.findByRole('tab', { name: 'Metrics selection' })
  await fireEvent.click(screen.getByRole('button', { name: 'Next step: Widget settings' }))
  await screen.findByRole('button', { name: /Graph/ })
}

describe('CreateCustomGraphWizard', () => {
  test('starts with an empty graph', async () => {
    renderWizard()

    expect(await screen.findByText('No metrics added')).toBeInTheDocument()
  })

  test('opens a stored embedded graph for editing in the data selection', async () => {
    renderWizard(STORED_WIDGET)

    await waitFor(() => expect(previews).not.toHaveLength(0))
    expect(previews[0]!.content.data_sources).toEqual([expect.objectContaining({ id: 'A' })])
    expect(screen.getByRole('tab', { name: 'Metrics selection' })).toBeInTheDocument()
  })

  test('previews the data selection over the widget time range', async () => {
    renderWizard(STORED_WIDGET)

    await waitFor(() => expect(previews).not.toHaveLength(0))
    const { start, end } = previews[0]!.requested_time_range
    expect(end - start).toBe(8 * 3600)
  })

  test('previews the widget with the selected graph in the widget settings', async () => {
    renderWizard(STORED_WIDGET)
    await gotoWidgetSettings()

    await waitFor(() => expect(discovered).not.toHaveLength(0))
    expect(discovered[0]!.data_sources).toEqual([expect.objectContaining({ id: 'A' })])
  })

  test('keeps the selected graph when going back to the data selection', async () => {
    renderWizard(STORED_WIDGET)
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Previous step' }))

    expect(await screen.findByDisplayValue(RRD_SOURCE.title)).toBeInTheDocument()
  })

  test('saves the widget as an embedded custom graph', async () => {
    const { onAddWidget } = renderWizard(STORED_WIDGET)
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Save widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(onAddWidget.mock.calls[0]![0]).toMatchObject({
      type: 'embedded_custom_graph',
      definition: { data_sources: [expect.objectContaining({ id: 'A', metric_name: 'util' })] },
      timerange: { type: 'graph', duration: 8 * 3600 }
    })
    expect(onAddWidget.mock.calls[0]![1].title.text).toBe('My graph')
  })

  test('saves the graph to the catalog and links the widget to it', async () => {
    const { onAddWidget } = renderWizard(STORED_WIDGET, true)
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Save to graph catalog' }))
    await userEvent.type(await screen.findByRole('textbox', { name: 'Title (required)' }), 'CPU')
    await waitFor(() =>
      expect(
        screen.getByRole<HTMLInputElement>('textbox', { name: 'Unique ID (required)' }).value
      ).toBe('custom_graph_1')
    )
    await fireEvent.click(screen.getByRole('button', { name: 'Save to catalog & save widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(created).toEqual([
      expect.objectContaining({
        name: 'custom_graph_1',
        title: 'CPU',
        content: expect.objectContaining({ data_sources: [expect.objectContaining({ id: 'A' })] })
      })
    ])
    expect(onAddWidget.mock.calls[0]![0]).toEqual({
      type: 'custom_graph',
      custom_graph: 'custom_graph_1',
      timerange: { type: 'graph', duration: 8 * 3600 },
      graph_render_options: expect.any(Object)
    })
    expect(onAddWidget.mock.calls[0]![1].title.text).toBe('My graph')
  })

  test('offers no saving to the catalog without the permission to edit custom graphs', async () => {
    renderWizard(STORED_WIDGET)
    await gotoWidgetSettings()

    expect(screen.queryByRole('button', { name: 'Save to graph catalog' })).not.toBeInTheDocument()
  })

  test('opens without a way back to the mode sub-menu when editing', async () => {
    renderWizard(STORED_WIDGET)
    await screen.findByRole('tab', { name: 'Metrics selection' })

    expect(screen.queryByRole('button', { name: 'Back' })).not.toBeInTheDocument()
  })

  test('edits without requesting a catalog endpoint', async () => {
    renderWizard(STORED_WIDGET)
    await gotoWidgetSettings()

    const requested = requests.map((request) => request.path)
    expect(requested.filter((path) => path.includes('/objects/custom_graph'))).toEqual([])
    expect(requested.filter((path) => path.includes('custom_graph_metadata'))).toEqual([])
  })
})
