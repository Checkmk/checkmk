/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { restApiHttp } from 'cmk-ui-library/vitest.msw'

type Schemas = components['schemas']

const METADATA: Schemas['CustomGraphMetadata'] = {
  description: '',
  hidden: false,
  is_show_more: false,
  public: { type: 'private' },
  sort_index: 99,
  topic: 'other'
}

/** A custom graph of the user admin. */
export function customGraphObject(
  name: string,
  title: string,
  content: Schemas['CustomGraphDefinition']
): Schemas['CustomGraphObject'] {
  return {
    domainType: 'custom_graph',
    id: name,
    title,
    links: [],
    extensions: { content, is_editable: true, metadata: METADATA, owner: 'admin' }
  }
}

/** Serves the catalog of custom graphs, each one owned by the user admin. */
export function customGraphCatalogHandler(graphs: { id: string; title: string }[]) {
  return restApiHttp.get('/domain-types/custom_graph_metadata/collections/all', ({ response }) =>
    response(200).json({
      domainType: 'custom_graph_metadata',
      id: 'all',
      links: [],
      value: graphs.map(({ id, title }) => ({
        domainType: 'custom_graph_metadata',
        id,
        title,
        links: [],
        extensions: { owner: 'admin', is_editable: true, metadata: METADATA }
      }))
    })
  )
}

/** Finds no graph for any custom graph that a widget shows, and records the inline definitions. */
export function customGraphDiscoveryHandler(
  definitions: Schemas['InlineCustomGraph']['definition'][]
) {
  return restApiHttp.post(
    '/domain-types/graph/actions/discover_custom_graphs/invoke',
    async ({ request, response }) => {
      const body = await request.json()
      if (body.type === 'inline') {
        definitions.push(body.definition)
      }
      return response(200).json({ graphs: [], no_data_message: null })
    }
  )
}

/** Creates each custom graph that it receives, and records the requests. */
export function customGraphCreationHandler(requests: Schemas['CreateCustomGraph'][]) {
  return restApiHttp.post(
    '/domain-types/custom_graph/collections/all',
    async ({ request, response }) => {
      const body = await request.json()
      requests.push(body)
      return response(200).json(customGraphObject(body.name, body.title, body.content), {
        headers: { ETag: '"1"' }
      })
    }
  )
}

/** Serves the configuration of the graph designer. */
export function designerConfigHandler() {
  return restApiHttp.get(
    '/domain-types/custom_graph/actions/designer_config/invoke',
    ({ response }) =>
      response(200).json({
        palette: ['#28a2f3', '#ff8400'],
        warning_color: '#ffd000',
        critical_color: '#ff3232',
        telemetry_metrics_available: false,
        create_services_available: false,
        telemetry_metrics_default_title: '$METRIC_NAME$',
        title_macros: []
      })
  )
}

/** Answers each preview of a custom graph without data, and records the requests. */
export function customGraphDataHandler(requests: Schemas['FetchCustomGraphData'][]) {
  return restApiHttp.post(
    '/domain-types/custom_graph/actions/fetch_data/invoke',
    async ({ request, response }) => {
      requests.push(await request.json())
      return response(200).json({
        internal: '{"graphs": []}',
        time_range: { start: 0, end: 3600, step: 60 },
        metrics: [],
        group_titles: [],
        horizontal_lines: [],
        warnings: [],
        errors: []
      })
    }
  )
}
