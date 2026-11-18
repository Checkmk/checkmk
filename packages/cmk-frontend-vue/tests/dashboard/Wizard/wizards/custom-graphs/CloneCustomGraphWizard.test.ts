/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { useProvideFilterDefinitions } from 'cmk-ui-library/components/filter'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import CloneCustomGraphWizard from '@/dashboard/components/Wizard/wizards/custom-graphs/CloneCustomGraphWizard.vue'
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
import { flushPromises } from '@tests/dashboard/utils'

import { filterDefinitions } from '../../../../graphing/designer/fixtures'
import {
  customGraphCatalogHandler,
  customGraphDataHandler,
  customGraphDiscoveryHandler,
  customGraphObject,
  designerConfigHandler
} from './customGraphHandlers'

vi.mock('@/graphing/components/TimeSeriesGraph', () => ({
  default: { inheritAttrs: false, template: '<div data-testid="time-series-graph" />' }
}))

const CONSTANTS = {
  responsive_grid_breakpoints: {},
  widgets: { embedded_custom_graph: { filter_context: { restricted_to_single: [] } } }
} as unknown as DashboardConstants

type Schemas = components['schemas']

function constantSource(id: string, title: string): Schemas['CustomGraphConstantDataSource'] {
  return {
    type: 'constant',
    id,
    title,
    line_type: 'line',
    mirrored: false,
    visible: true,
    color: '#28a2f3',
    value: 100
  }
}

const CATALOG_GRAPHS: Record<
  string,
  { title: string; data_sources: Schemas['CustomGraphDefinition']['data_sources'] }
> = {
  cpu: { title: 'CPU', data_sources: [constantSource('A', 'Upper'), constantSource('B', 'Lower')] },
  memory: { title: 'Memory', data_sources: [constantSource('M', 'Used')] }
}

const GRAPH_OPTIONS: Schemas['CustomGraphOptions'] = {
  unit: { type: 'first_entry_with_unit' },
  explicit_vertical_range: { type: 'auto' },
  omit_zero_metrics: true
}

const previews = useRequestRecords<Schemas['FetchCustomGraphData']>()

const server = useMswServer(
  designerConfigHandler(),
  customGraphCatalogHandler(
    Object.entries(CATALOG_GRAPHS).map(([id, graph]) => ({ id, title: graph.title }))
  ),
  restApiHttp.get('/objects/custom_graph/{name}', ({ params, response }) => {
    const graph = CATALOG_GRAPHS[params.name]
    return graph === undefined
      ? undefined
      : response(200).json(
          customGraphObject(params.name, graph.title, {
            data_sources: graph.data_sources,
            graph_options: GRAPH_OPTIONS
          }),
          { headers: { ETag: '"1"' } }
        )
  }),
  graphTimeRangesHandler([{ title: 'Last 4 hours', seconds: 4 * 3600 }]),
  customGraphDataHandler(previews),
  customGraphDiscoveryHandler([]),
  widgetTitlesHandler('Computed title'),
  widgetAttributesHandler()
)
const requests = useRequestLog(server)
useAnsweredRequestsAfterEach(server)

const answeredCatalogGraphs = useRequestRecords<string>()
server.events.on('response:mocked', ({ request }) => {
  const path = new URL(request.url).pathname
  if (path.includes('/objects/custom_graph/')) {
    answeredCatalogGraphs.push(decodeURIComponent(path.split('/').at(-1)!))
  }
})

beforeEach(() => {
  // Suspense announces that it is experimental.
  vi.spyOn(console, 'info').mockImplementation(() => {})
})

const LINKED_WIDGET = {
  content: {
    type: 'custom_graph',
    custom_graph: 'cpu',
    timerange: { type: 'graph', duration: 4 * 3600 },
    graph_render_options: {}
  },
  filter_context: { filters: {}, uses_infos: [] },
  general_settings: {
    title: { text: '$DEFAULT_TITLE$', render_mode: 'with_background' },
    render_background: true
  }
} as unknown as WidgetSpec

function renderWizard(
  editWidgetSpec: WidgetSpec | null = null,
  linkedGraph: string | null = null,
  mayEditCustomGraph = false
) {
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
          h(CloneCustomGraphWizard, {
            tick: 0,
            range: makeContentProps(null).range,
            dashboardKey: { name: 'main', owner: '' },
            contextFilters: {},
            editWidgetSpec,
            linkedGraph,
            onAddWidget
          })
        )
    }
  })
  render(provider)
  return { onAddWidget }
}

function catalogRequests(): string[] {
  return requests
    .filter(({ method, path }) => method === 'GET' && path.startsWith('/objects/custom_graph/'))
    .map(({ path }) => decodeURIComponent(path.split('/').at(-1)!))
}

function previewedSourceIds(): string[][] {
  return previews.map((preview) => preview.content.data_sources.map((source) => source.id))
}

async function pickGraph(title: string): Promise<void> {
  await userEvent.click(screen.getByRole('button', { name: 'Clone custom graph' }))
  await userEvent.click(await screen.findByRole('menuitem', { name: title }))
}

async function editTheFirstRow(): Promise<void> {
  const [firstTitle] = await screen.findAllByLabelText('Title')
  await fireEvent.update(firstTitle!, 'Edited')
}

async function gotoWidgetSettings(): Promise<void> {
  await fireEvent.click(screen.getByRole('button', { name: 'Next step: Widget settings' }))
  await screen.findByRole('button', { name: /Graph/ })
}

/** Holds back each catalog graph until it is released by name. */
function holdCatalogGraphs(): (name: string) => void {
  const releases = new Map<string, () => void>()
  server.use(
    restApiHttp.get('/objects/custom_graph/{name}', async ({ params }) => {
      await new Promise<void>((resolve) => releases.set(params.name, resolve))
      return undefined
    })
  )
  return (name) => releases.get(name)!()
}

const LOAD_FAILURE = { title: 'Server unavailable', detail: 'Try again later.' }

function failNextCatalogGraph(): void {
  let failed = false
  server.use(
    restApiHttp.get('/objects/custom_graph/{name}', ({ response }) => {
      if (failed) {
        return undefined
      }
      failed = true
      return response.untyped(HttpResponse.json({ ...LOAD_FAILURE, status: 503 }, { status: 503 }))
    })
  )
}

describe('CloneCustomGraphWizard', () => {
  test('offers the catalog graphs in the clone menu', async () => {
    renderWizard()

    await userEvent.click(screen.getByRole('button', { name: 'Clone custom graph' }))

    expect(await screen.findByRole('menuitem', { name: 'CPU' })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Memory' })).toBeInTheDocument()
  })

  test('loads the picked graph of its owner', async () => {
    renderWizard()

    await pickGraph('CPU')

    await waitFor(() =>
      expect(
        requests
          .filter(({ path }) => path === '/objects/custom_graph/cpu')
          .map(({ query }) => query.get('owner'))
      ).toEqual(['admin'])
    )
  })

  test('shows the picked graph next to the clone menu', async () => {
    renderWizard()

    await pickGraph('CPU')

    expect(await screen.findByRole('heading', { name: 'CPU' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clone custom graph' })).toHaveTextContent('')
  })

  test('keeps the clone menu icon-only when coming back to the data selection', async () => {
    renderWizard()
    await pickGraph('CPU')
    await screen.findAllByLabelText('Title')
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Previous step' }))

    expect(await screen.findByRole('heading', { name: 'CPU' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clone custom graph' })).toHaveTextContent('')
  })

  test('asks for a graph before the widget settings', async () => {
    renderWizard()

    await fireEvent.click(screen.getByRole('button', { name: 'Next step: Widget settings' }))

    expect(await screen.findByText('Select a custom graph to clone.')).toBeInTheDocument()
  })

  test('opens the selected graph as an editable copy', async () => {
    renderWizard()

    await pickGraph('CPU')

    await waitFor(() => expect(previewedSourceIds()).toContainEqual(['A', 'B']))
    expect(await screen.findAllByLabelText('Title')).toHaveLength(2)
  })

  test('replaces an unedited copy without asking', async () => {
    renderWizard()
    await pickGraph('CPU')
    await screen.findAllByLabelText('Title')

    await pickGraph('Memory')

    await waitFor(() => expect(previewedSourceIds()).toContainEqual(['M']))
    expect(screen.queryByText('Discard your changes?')).not.toBeInTheDocument()
  })

  test('asks before replacing an edited copy with another graph', async () => {
    renderWizard()
    await pickGraph('CPU')
    await editTheFirstRow()

    await pickGraph('Memory')

    expect(await screen.findByText('Discard your changes?')).toBeInTheDocument()
    expect(catalogRequests()).toEqual(['cpu'])
  })

  test('keeps the edited copy when replacing it is declined', async () => {
    renderWizard()
    await pickGraph('CPU')
    await editTheFirstRow()
    await pickGraph('Memory')

    await fireEvent.click(await screen.findByRole('button', { name: 'Keep editing' }))

    expect(catalogRequests()).toEqual(['cpu'])
    expect(screen.getAllByLabelText('Title')[0]).toHaveValue('Edited')
  })

  test('replaces the edited copy when discarding is confirmed', async () => {
    renderWizard()
    await pickGraph('CPU')
    await editTheFirstRow()
    await pickGraph('Memory')

    await fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))

    await waitFor(() => expect(catalogRequests()).toEqual(['cpu', 'memory']))
    await waitFor(() => expect(screen.getAllByLabelText('Title')).toHaveLength(1))
  })

  test('ignores an earlier graph that loads after a later pick', async () => {
    renderWizard()
    const release = holdCatalogGraphs()
    await pickGraph('CPU')
    await pickGraph('Memory')
    await waitFor(() => expect(catalogRequests()).toEqual(['cpu', 'memory']))

    release('cpu')
    await waitFor(() => expect(answeredCatalogGraphs).toContain('cpu'))
    await flushPromises()

    expect(screen.queryAllByLabelText('Title')).toHaveLength(0)
    release('memory')
    await waitFor(() => expect(screen.getAllByLabelText('Title')).toHaveLength(1))
  })

  test('lets a graph that failed to load be picked again', async () => {
    renderWizard()
    failNextCatalogGraph()
    await pickGraph('CPU')
    await screen.findByText(`${LOAD_FAILURE.title}: ${LOAD_FAILURE.detail}`)

    await pickGraph('CPU')

    expect(await screen.findAllByLabelText('Title')).toHaveLength(2)
    expect(
      screen.queryByText(`${LOAD_FAILURE.title}: ${LOAD_FAILURE.detail}`)
    ).not.toBeInTheDocument()
  })

  test('titles the widget after the cloned graph', async () => {
    const { onAddWidget } = renderWizard()
    await pickGraph('CPU')
    await screen.findAllByLabelText('Title')
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Add & place widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(onAddWidget.mock.calls[0]![1].title.text).toBe('CPU')
  })

  test('saves the edited copy as an embedded custom graph', async () => {
    const { onAddWidget } = renderWizard()
    await pickGraph('CPU')
    await editTheFirstRow()
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Add & place widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(onAddWidget.mock.calls[0]![0]).toMatchObject({
      type: 'embedded_custom_graph',
      definition: {
        data_sources: [
          expect.objectContaining({ id: 'A', title: 'Edited' }),
          expect.objectContaining({ id: 'B', title: 'Lower' })
        ],
        graph_options: GRAPH_OPTIONS
      }
    })
  })

  test('suggests an ID for the copy of the cloned graph when saving it to the catalog', async () => {
    renderWizard(null, null, true)
    await pickGraph('CPU')
    await screen.findAllByLabelText('Title')
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Save to graph catalog' }))

    const idInput = await screen.findByRole<HTMLInputElement>('textbox', {
      name: 'Unique ID (required)'
    })
    await waitFor(() => expect(idInput.value).toBe('cpu_clone'))
  })

  test('saves without writing to the catalog', async () => {
    const { onAddWidget } = renderWizard()
    await pickGraph('CPU')
    await editTheFirstRow()
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Add & place widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(requests.filter(({ method }) => method === 'PUT')).toEqual([])
    const posted = requests.filter(({ method }) => method === 'POST').map(({ path }) => path)
    expect(
      posted.filter((path) => path.startsWith('/domain-types/custom_graph/collections'))
    ).toEqual([])
  })

  test('opens a switched linked widget with a copy of its graph', async () => {
    renderWizard(LINKED_WIDGET, 'cpu')

    expect(await screen.findByRole('heading', { name: 'CPU' })).toBeInTheDocument()
    await waitFor(() => expect(previewedSourceIds()).toContainEqual(['A', 'B']))
  })

  test('tells when the graph of a switched linked widget is not in the catalog', async () => {
    renderWizard(LINKED_WIDGET, 'deleted')

    expect(
      await screen.findByText('The linked custom graph is not available for cloning.')
    ).toBeInTheDocument()
    expect(catalogRequests()).toEqual([])
  })

  test('saves a switched linked widget as an embedded copy with its time range', async () => {
    const { onAddWidget } = renderWizard(LINKED_WIDGET, 'cpu')
    await screen.findAllByLabelText('Title')
    await gotoWidgetSettings()

    await fireEvent.click(screen.getByRole('button', { name: 'Save widget' }))

    await waitFor(() => expect(onAddWidget).toHaveBeenCalled())
    expect(onAddWidget.mock.calls[0]![0]).toMatchObject({
      type: 'embedded_custom_graph',
      definition: { data_sources: [expect.objectContaining({ id: 'A' }), expect.anything()] },
      timerange: { type: 'graph', duration: 4 * 3600 }
    })
    expect(onAddWidget.mock.calls[0]![1].title.text).toBe('CPU')
  })
})
