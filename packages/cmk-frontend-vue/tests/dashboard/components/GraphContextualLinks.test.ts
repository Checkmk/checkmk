/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { describe, expect, test } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import GraphContextualLinks from '@/dashboard/components/GraphContextualLinks.vue'
import type { GraphLinks, GraphService, SingleTimeseriesContent } from '@/dashboard/types/widget'
import type { Metric } from '@/graphing'

const H1_CPU: GraphService = { site_id: 's1', host_name: 'h1', service_description: 'CPU' }
const H2_CPU: GraphService = { site_id: 's1', host_name: 'h2', service_description: 'CPU' }

const CONTENT: SingleTimeseriesContent = {
  type: 'single_timeseries',
  metric: 'util',
  color: 'default_theme',
  timerange: 'dashboard',
  graph_render_options: {},
  contextual_link: {
    type: 'inherited',
    location: { type: 'views', name: 'service' },
    include_context: false,
    include_time_range: false,
    show_filter_form: false,
    show_filters_and_time_range: true
  }
}

const GRAPH_LINKS: GraphLinks = {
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
  services: [H1_CPU, H2_CPU].map((service) => ({
    ...service,
    link_properties: {
      links: [{ host: { status: 'encoded', variables: { host: service.host_name } } }]
    }
  }))
}

function metric(name: string, origin: GraphService): Metric {
  return {
    metadata: {
      name,
      title: `Title of ${name}`,
      unit: {
        notation: 'decimal',
        symbol: '',
        precision: { type: 'auto', digits: 2 },
        convertible: true
      },
      color: '#ff0000',
      attributes: [],
      origin
    },
    render: { shape: 'line', inverse: false },
    data_points: []
  }
}

useMswServer(
  restApiHttp.post('/domain-types/dashboard/actions/compute-graph-links/invoke', ({ response }) =>
    response(200).json({ domainType: 'widget-compute', value: GRAPH_LINKS })
  )
)

/** Renders the links of a graph of two services next to the metrics they highlight. */
function renderLinks(): { removeLinks: () => void } {
  const shown = ref(true)
  const highlighted = ref<string[]>([])
  render(
    defineComponent({
      setup: () => () => [
        shown.value
          ? h(GraphContextualLinks, {
              content: CONTENT,
              context: {},
              singleService: null,
              metrics: [metric('a', H1_CPU), metric('b', H2_CPU)],
              timeRange: { start: 1000, end: 2000 },
              followsDashboard: false,
              setShown: () => {},
              highlight: (names: string[]) => (highlighted.value = names)
            })
          : null,
        h('output', { 'aria-label': 'Highlighted' }, highlighted.value.join(','))
      ]
    })
  )
  return { removeLinks: () => (shown.value = false) }
}

async function hoverLine(host: string): Promise<void> {
  await userEvent.click(await screen.findByRole('button', { name: 'Contextual links' }))
  await userEvent.hover(await screen.findByRole('menuitem', { name: new RegExp(`^${host} `) }))
}

describe('the contextual links of a graph of several services', () => {
  test('hovering a line in the menu highlights its metric', async () => {
    renderLinks()

    await hoverLine('h2')

    await waitFor(() => expect(screen.getByLabelText('Highlighted')).toHaveTextContent(/^b$/))
  })

  test('removing the links while a line is highlighted clears the highlight', async () => {
    const { removeLinks } = renderLinks()
    await hoverLine('h2')
    await waitFor(() => expect(screen.getByLabelText('Highlighted')).toHaveTextContent(/^b$/))

    removeLinks()

    await waitFor(() => expect(screen.getByLabelText('Highlighted')).toHaveTextContent(/^$/))
  })
})
