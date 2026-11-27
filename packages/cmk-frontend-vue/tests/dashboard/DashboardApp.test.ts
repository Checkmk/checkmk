/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { configure, render, screen } from '@testing-library/vue'
import { HttpResponse, http } from 'msw'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { defineComponent, h, toRaw } from 'vue'

import DashboardApp from '@/dashboard/DashboardApp.vue'
import {
  type DashboardConstants,
  DashboardFeatures,
  DashboardLayout,
  type DashboardMetadata
} from '@/dashboard/types/dashboard'
import type { DashboardPageProperties } from '@/dashboard/types/page'
import type {
  ResponsiveGridWidgetLayout,
  ResponsiveGridWidgetLayouts
} from '@/dashboard/types/widget'

import { useMswServer } from '@tests/vitest.msw'

// reka's dialog warns about the missing DialogTitle of the bare slide-in, which fails the test.
vi.mock('@/components/CmkSlideIn', () => ({
  default: defineComponent({
    name: 'CmkSlideIn',
    props: {
      open: { type: Boolean, required: true },
      ariaLabel: { type: String, default: undefined }
    },
    setup(props, { slots }) {
      return () =>
        props.open
          ? h('div', { role: 'dialog', 'aria-label': props.ariaLabel }, slots.default?.())
          : null
    }
  })
}))

// The default client singleton captures `globalThis.fetch` at import time, before
// server.listen() patches it. Re-create it with a lazy fetch wrapper so MSW can intercept.
vi.mock('@/lib/rest-api-client/client', async (importOriginal) => {
  const mod = await importOriginal<Record<string, unknown>>()
  const createClientImpl = (await import('openapi-fetch')).default
  return {
    ...mod,
    default: createClientImpl({
      baseUrl: `${location.protocol}//${location.host}/api/internal`,
      credentials: 'include',
      headers: { Accept: 'application/json' },
      fetch: (...args: Parameters<typeof globalThis.fetch>) => globalThis.fetch(...args)
    })
  }
})

// Each test renders the whole app: the first render alone takes half a second here, and CI can be
// several times slower while other workers run alongside.
vi.setConfig({ testTimeout: 20_000 })
configure({ asyncUtilTimeout: 5_000 })

const API = `${location.protocol}//${location.host}/api/internal`
const OWNER = 'harry'
const SOURCE_ID = 'anchored_source'
const SOURCE_TITLE = 'Anchored dashboard to migrate'
const REFUSAL = 'Dashboard ID already exists'
const CLONE_ENDPOINT = `${API}/domain-types/dashboard_responsive_grid/actions/clone_from_relative_grid/invoke`

const constants: DashboardConstants = {
  responsive_grid_breakpoints: {
    XS: { min_width: 280, columns: 4 },
    S: { min_width: 535, columns: 8 },
    M: { min_width: 705, columns: 12 },
    L: { min_width: 961, columns: 12 },
    XL: { min_width: 1217, columns: 24 }
  },
  widgets: {
    static_text: {
      filter_context: { restricted_to_single: [] },
      title_macros: [],
      layout: {
        relative: {
          initial_size: { width: 30, height: 10 },
          minimum_size: { width: 10, height: 5 },
          initial_position: { x: 1, y: 1 },
          is_resizable: true
        },
        responsive: {
          XS: { minimum_size: { columns: 4, rows: 4 }, initial_size: { columns: 4, rows: 7 } },
          S: { minimum_size: { columns: 4, rows: 4 }, initial_size: { columns: 4, rows: 7 } },
          M: { minimum_size: { columns: 4, rows: 4 }, initial_size: { columns: 6, rows: 7 } },
          L: { minimum_size: { columns: 3, rows: 4 }, initial_size: { columns: 4, rows: 7 } },
          XL: { minimum_size: { columns: 3, rows: 4 }, initial_size: { columns: 6, rows: 7 } }
        }
      }
    }
  }
}

const metadata: DashboardMetadata = {
  name: SOURCE_ID,
  owner: OWNER,
  is_built_in: false,
  is_editable: true,
  layout_type: 'relative_grid',
  display: {
    title: SOURCE_TITLE,
    topic: { name: 'overview', breadcrumb: [] },
    hidden: false,
    sort_index: 99,
    hide_in_drop_down_menus: false
  }
}

const generalSettings = {
  title: { text: SOURCE_TITLE, render: true, include_context: false },
  description: '',
  menu: { topic: 'overview', sort_index: 99, search_terms: [], is_show_more: false },
  visibility: { hide_in_monitor_menu: false, hide_in_drop_down_menus: false, share: 'no' }
}

function staticTextWidget(
  title: string,
  position: { x: number; y: number },
  size: { width: number; height: number }
) {
  return {
    general_settings: {
      title: { text: title, render_mode: 'with_background' },
      render_background: true
    },
    content: { type: 'static_text', text: `Content of ${title}` },
    filter_context: { uses_infos: [], filters: {} },
    layout: { type: 'relative_grid', position, size }
  }
}

// Relative grid units are 10 px raster cells: two widgets side by side above one as wide as both.
const sourceWidgets = {
  top_left: staticTextWidget('Top left', { x: 1, y: 1 }, { width: 40, height: 30 }),
  top_right: staticTextWidget('Top right', { x: 41, y: 1 }, { width: 40, height: 30 }),
  bottom: staticTextWidget('Bottom', { x: 1, y: 31 }, { width: 80, height: 30 })
}
const SOURCE_TEXT = sourceWidgets.bottom.content.text

const sourceDashboard = {
  owner: OWNER,
  last_modified_at: '2026-10-01T00:00:00Z',
  is_built_in: false,
  public_token: null,
  general_settings: generalSettings,
  filter_context: {
    restricted_to_single: [],
    filters: {},
    mandatory_context_filters: []
  },
  layout: { type: 'relative_grid' },
  widgets: sourceWidgets
}

const pageProperties: DashboardPageProperties = {
  initial_breadcrumb: [],
  dashboard: {
    metadata,
    filter_context: { context: {}, application_mode: 'overwrite' }
  },
  mode: 'display',
  url_params: {},
  links: { list_dashboards: '', user_guide: '' },
  available_layouts: [DashboardLayout.RELATIVE_GRID, DashboardLayout.RESPONSIVE_GRID],
  available_features: { dashboard_features: DashboardFeatures.UNRESTRICTED, ntop_active: false },
  permissions: {
    publish_to_all: false,
    publish_to_contact_groups: false,
    publish_to_foreign_contact_groups: false,
    publish_to_sites: false
  },
  shareable_contact_groups: [],
  shareable_sites: [],
  logged_in_user: OWNER
}

function emptyCollection(domainType: string) {
  return HttpResponse.json({ domainType, id: 'all', links: [], value: [] })
}

function refusal() {
  return HttpResponse.json({ title: 'Bad Request', status: 400, detail: REFUSAL }, { status: 400 })
}

const server = useMswServer(
  http.get(`${API}/domain-types/visual_filter/collections/all`, () =>
    emptyCollection('visual_filter')
  ),
  http.get(`${API}/domain-types/visual_filter_group/collections/all`, () =>
    emptyCollection('visual_filter_group')
  ),
  http.get(`${API}/objects/constant/visual_info/collections/all`, () =>
    emptyCollection('constant')
  ),
  http.get(`${API}/domain-types/icon/collections/all`, () => emptyCollection('icon')),
  http.get(`${API}/domain-types/icon_category/collections/all`, () =>
    emptyCollection('icon_category')
  ),
  http.get(`${API}/domain-types/icon_emblem/collections/all`, () => emptyCollection('icon_emblem')),
  http.get(`${API}/domain-types/pagetype_topic/collections/all`, () =>
    HttpResponse.json({
      domainType: 'pagetype_topic',
      id: 'all',
      links: [],
      value: [
        {
          domainType: 'pagetype_topic',
          id: 'overview',
          title: 'Overview',
          links: [],
          extensions: { sort_index: 1, is_default: true }
        }
      ]
    })
  ),
  http.post(`${API}/domain-types/dashboard/actions/compute-widget-titles/invoke`, () =>
    HttpResponse.json({
      domainType: 'dashboard',
      id: 'titles',
      links: [],
      extensions: {
        titles: Object.fromEntries(
          Object.entries(sourceWidgets).map(([widgetId, widget]) => [
            widgetId,
            widget.general_settings.title.text
          ])
        )
      }
    })
  ),
  http.get(`${API}/objects/constant/dashboard`, () =>
    HttpResponse.json({ domainType: 'constant', id: 'dashboard', links: [], extensions: constants })
  ),
  http.get(`${API}/objects/dashboard_metadata/${SOURCE_ID}`, () =>
    HttpResponse.json({
      domainType: 'dashboard_metadata',
      id: SOURCE_ID,
      links: [],
      extensions: metadata
    })
  ),
  http.get(`${API}/domain-types/dashboard_metadata/collections/all`, () =>
    HttpResponse.json({
      domainType: 'dashboard_metadata',
      id: 'all',
      links: [],
      value: [{ domainType: 'dashboard_metadata', id: SOURCE_ID, links: [], extensions: metadata }]
    })
  ),
  http.get(`${API}/objects/dashboard_relative_grid/${SOURCE_ID}`, () =>
    HttpResponse.json({
      domainType: 'dashboard_relative_grid',
      id: SOURCE_ID,
      links: [],
      extensions: sourceDashboard
    })
  ),
  http.post(CLONE_ENDPOINT, refusal)
)

// The page loads core-js, whose structuredClone copies the reactive proxies the app clones;
// the native one of the test runtime refuses them.
const nativeStructuredClone = globalThis.structuredClone
beforeEach(() => {
  vi.stubGlobal('structuredClone', (value: unknown) => nativeStructuredClone(toRaw(value)))
  // Vue logs an "experimental feature" notice whenever <Suspense> renders, which fails the test.
  vi.spyOn(console, 'info').mockImplementation(() => {})
})

function captureMigrationRequests(): {
  widget_layouts: Record<string, ResponsiveGridWidgetLayouts>
}[] {
  const sentBodies: { widget_layouts: Record<string, ResponsiveGridWidgetLayouts> }[] = []
  server.use(
    http.post(CLONE_ENDPOINT, async ({ request }) => {
      sentBodies.push(
        (await request.json()) as { widget_layouts: Record<string, ResponsiveGridWidgetLayouts> }
      )
      // Accepting the clone would navigate to the copy, which jsdom cannot do.
      return refusal()
    })
  )
  return sentBodies
}

function placementAtWidestBreakpoint(
  layouts: ResponsiveGridWidgetLayouts
): ResponsiveGridWidgetLayout {
  return layouts.layouts['default']!['XL']!
}

function endColumnOf(placement: ResponsiveGridWidgetLayout): number {
  return placement.position.x + placement.size.columns
}

function endRowOf(placement: ResponsiveGridWidgetLayout): number {
  return placement.position.y + placement.size.rows
}

// jsdom lays nothing out and computes no padding, while the anchored grid takes its width from
// the right edge of its container minus the container's padding. So every element gets the
// given box and no padding.
function layOutEveryElementIn(box: { width: number; height: number }): void {
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(
    () =>
      ({
        x: 0,
        y: 0,
        top: 0,
        left: 0,
        right: box.width,
        bottom: box.height,
        width: box.width,
        height: box.height,
        toJSON: () => ({})
      }) as DOMRect
  )
  const noPadding = document.createElement('style')
  noPadding.textContent = '* { padding-right: 0px; }'
  document.head.append(noPadding)
  onTestFinished(() => noPadding.remove())
}

async function migrateTheDashboard(): Promise<void> {
  const user = userEvent.setup()
  render(DashboardApp, { props: pageProperties })
  await screen.findByText(SOURCE_TEXT)

  await user.click(screen.getByRole('button', { name: 'Settings' }))
  await user.click(screen.getByText('Clone as responsive dashboard'))
  await user.click(await screen.findByRole('button', { name: 'Clone' }))
}

describe('DashboardApp', () => {
  it('tells why the migration of the dashboard failed', async () => {
    await migrateTheDashboard()

    expect(await screen.findByText('Dashboard not cloned')).toBeInTheDocument()
    expect(screen.getByText(`Bad Request: ${REFUSAL}`)).toBeInTheDocument()
  })

  it('keeps the anchored dashboard open when its migration fails', async () => {
    await migrateTheDashboard()

    await screen.findByText('Dashboard not cloned')
    expect(screen.getByText(SOURCE_TEXT)).toBeInTheDocument()
  })

  it('tells that the layout of the dashboard could not be measured', async () => {
    layOutEveryElementIn({ width: 0, height: 0 })
    const sentBodies = captureMigrationRequests()

    await migrateTheDashboard()

    expect(await screen.findByText('Dashboard not cloned')).toBeInTheDocument()
    expect(
      screen.getByText('The current layout could not be measured. Reload the page and try again.')
    ).toBeInTheDocument()
    expect(sentBodies).toEqual([])
  })

  it('sends the measured arrangement of the widgets with the migration', async () => {
    layOutEveryElementIn({ width: window.innerWidth, height: window.innerHeight })
    const sentBodies = captureMigrationRequests()

    await migrateTheDashboard()

    await screen.findByText('Dashboard not cloned')
    const [{ widget_layouts: widgetLayouts }] = sentBodies as [(typeof sentBodies)[number]]
    const topLeft = placementAtWidestBreakpoint(widgetLayouts['top_left']!)
    const topRight = placementAtWidestBreakpoint(widgetLayouts['top_right']!)
    const bottom = placementAtWidestBreakpoint(widgetLayouts['bottom']!)
    expect(topRight.position).toEqual({ x: endColumnOf(topLeft), y: topLeft.position.y })
    expect(bottom.position).toEqual({ x: topLeft.position.x, y: endRowOf(topLeft) })
    expect(endColumnOf(bottom)).toBe(endColumnOf(topRight))
  })
})
