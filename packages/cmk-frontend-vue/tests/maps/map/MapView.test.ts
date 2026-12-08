/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { type PropType, defineComponent, h } from 'vue'

import type { SignedMap } from '@/maps/api/mapConfig'
import MapViewComponent from '@/maps/map/MapView.vue'
import type {
  MapAccess,
  MapConfig,
  MapElement,
  MapRead,
  MapStates,
  MapView
} from '@/maps/types/api'

import { aMap, aMapAccess, aState, anObject, newMapView } from '../support/fixtures'
import { aSession, fakeMapsServices, fullCapabilities, provideServices } from '../support/services'

// connectToMap opens an EventSource; jsdom has none. A minimal stand-in keeps the
// SSE path from throwing without driving any events (this suite tests dispatch,
// not the live stream).
class FakeEventSource {
  static readonly OPEN = 1
  onopen: (() => void) | null = null
  onmessage: ((e: MessageEvent) => void) | null = null
  onerror: (() => void) | null = null
  readyState = 0
  constructor(public url: string) {}
  close() {
    this.readyState = 2
  }
}

// The per-type renderers are the observable output of the dispatch under test:
// each gets a recognisable stub so a test can assert exactly one is mounted. The
// overlay/modal children are irrelevant to dispatch and auto-stubbed away.
const rendererStub = (testid: string) => ({ template: `<div data-testid="${testid}" />` })
const stubs = {
  // Keyed by the tag the view uses: the per-type views are async components, so
  // there is no component name to stub them by.
  'geo-map-view': rendererStub('renderer-geo'),
  'radar-map-view': rendererStub('renderer-radar'),
  'folder-tree-map-view': rendererStub('renderer-foldertree'),
  'flow-map-view': rendererStub('renderer-flow'),
  'presentation-map-view': rendererStub('renderer-presentation'),
  MapCanvas: rendererStub('renderer-static'),
  MapSearch: true,
  ProblemsOnlyToggle: true,
  DetailDrawer: true,
  MapsLink: true,
  CmkLoading: true,
  CmkButton: true,
  teleport: true
}

function signedMap(
  view: MapView,
  extra: Partial<MapConfig> = {},
  access: Partial<MapAccess> = {}
): SignedMap {
  const config: MapConfig = aMap({
    name: 'map1',
    alias: 'Map 1',
    icon_size: 30,
    connection_id: 'live_1',
    rotation_interval: 0,
    sort_order: 0,
    click_action: 'link',
    view,
    objects: [],
    ...extra
  })
  return {
    config,
    config_b64: 'cfg',
    sig: 'sig',
    access: aMapAccess(access),
    map_link_titles: {},
    etag: '"etag"'
  }
}

let services: ReturnType<typeof fakeMapsServices>

// Navigation reloads the page between the list and a map, so the URL is set
// before the services read it, as a page load would.
function openMapPage(): void {
  window.history.replaceState({}, '', '/site/check_mk/maps.py?name=map1')
}

// Kiosk mode comes with a page load; the services, already built, read the
// address again as they do on a history step.
function openWall(search: string): void {
  window.history.replaceState({}, '', `/site/check_mk/maps.py${search}`)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

function opensMap(
  view: MapView,
  extra: Partial<MapConfig> = {},
  access: Partial<MapAccess> = {}
): void {
  vi.mocked(services.apis.mapConfig.get).mockResolvedValue(signedMap(view, extra, access))
}

function renderMap(extraStubs: Record<string, unknown> = {}) {
  const { global: provided } = provideServices(services)
  return render(MapViewComponent, {
    global: { ...provided, stubs: { ...stubs, ...extraStubs } }
  })
}

const allRendererTestIds = [
  'renderer-geo',
  'renderer-radar',
  'renderer-foldertree',
  'renderer-flow',
  'renderer-presentation',
  'renderer-static'
]

// Assert the named renderer is the only one on screen.
async function expectOnlyRenderer(testid: string) {
  await waitFor(() => expect(screen.getByTestId(testid)).toBeInTheDocument())
  for (const other of allRendererTestIds) {
    if (other !== testid) {
      expect(screen.queryByTestId(other)).toBeNull()
    }
  }
}

// The static map is the one view this file lets render for real: the others are
// stubbed at their tag. Its chunk is loaded up front so the dynamic import is not
// on the clock of every ``waitFor`` below.
beforeAll(async () => {
  await import('@/maps/map/static/StaticMapView.vue')
})

describe('MapView – map-type dispatch', () => {
  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('renders the static MapCanvas for a static view', async () => {
    opensMap(newMapView('static'))
    renderMap()
    await expectOnlyRenderer('renderer-static')
  })

  it('renders the GeoMapView for a geo map view', async () => {
    opensMap(newMapView('geo'))
    renderMap()
    await expectOnlyRenderer('renderer-geo')
  })

  it('renders the RadarMapView for a radar view', async () => {
    opensMap(newMapView('radar'))
    renderMap()
    await expectOnlyRenderer('renderer-radar')
  })

  it('renders the FolderTreeMapView for a foldertree view', async () => {
    opensMap(newMapView('foldertree'))
    renderMap()
    await expectOnlyRenderer('renderer-foldertree')
  })

  it('renders the FlowMapView for a flow view', async () => {
    opensMap(newMapView('flow'))
    renderMap()
    await expectOnlyRenderer('renderer-flow')
  })

  it('renders the PresentationMapView for a presentation view', async () => {
    opensMap(newMapView('presentation'))
    renderMap()
    await expectOnlyRenderer('renderer-presentation')
  })

  it('dispatches on the view type alone, connection or not', async () => {
    // What a flow map without a connection says is its own view's business.
    opensMap(newMapView('flow'), { connection_id: '' })
    renderMap()
    await expectOnlyRenderer('renderer-flow')
  })
})

describe('MapView – the area around a static map', () => {
  beforeEach(() => {
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
    services.nav.replace({ view: 'map', name: 'map1' })
  })

  async function renderedArea(extra: Partial<MapConfig>): Promise<HTMLElement> {
    opensMap(newMapView('static'), { background_color: '#ffcc00', ...extra })
    const { container } = renderMap()
    await expectOnlyRenderer('renderer-static')
    return container.querySelector<HTMLElement>('.maps-static-map-view')!
  }

  it('takes the map color in the NagVis-compatible renderer, as a NagVis page does', async () => {
    const area = await renderedArea({ render_mode: 'nagvis_classic' })
    expect(area.style.backgroundColor).toBe('rgb(255, 204, 0)')
  })

  it('keeps the theme around a map in the default renderer', async () => {
    const area = await renderedArea({ render_mode: 'default' })
    expect(area.style.backgroundColor).toBe('')
  })
})

describe('MapView – a map of grids without objects', () => {
  const emptyText = 'No hosts or services match the grids on this map.'

  beforeEach(() => {
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
    services.nav.replace({ view: 'map', name: 'map1' })
    opensMap(newMapView('static'), { objects: [anObject({ id: 'g', type: 'grid' })] })
  })

  it('says nothing before the states arrive', async () => {
    renderMap()
    await expectOnlyRenderer('renderer-static')

    expect(screen.queryByText(emptyText)).toBeNull()
    expect(screen.queryByText(/No objects yet/)).toBeNull()
  })

  it('says the grids add nothing once the states arrived', async () => {
    renderMap()
    await expectOnlyRenderer('renderer-static')

    services.states.lastUpdate.value = 1

    expect(await screen.findByText(emptyText)).toBeInTheDocument()
  })

  it('says a grid failed rather than that it adds nothing', async () => {
    // Only who may edit the map is sent to the editor.
    openMapPage()
    services = fakeMapsServices()
    services.nav.replace({ view: 'map', name: 'map1' })
    opensMap(newMapView('static'), { objects: [anObject({ id: 'g', type: 'grid' })] })
    renderMap()
    await expectOnlyRenderer('renderer-static')

    services.states.states.value = {
      g: aState({ object_id: 'g', type: 'grid', state: 'PENDING', stale: true })
    }
    services.states.lastUpdate.value = 1

    expect(
      await screen.findByRole('status', {
        name: 'Livestatus could not read the objects a grid of this map adds. The editor shows which grid it is.'
      })
    ).toHaveTextContent('Grid failed')
    expect(screen.queryByText(emptyText)).toBeNull()
  })

  it('sends no one to the editor who cannot open it', async () => {
    opensMap(
      newMapView('static'),
      { objects: [anObject({ id: 'g', type: 'grid' })] },
      { can_edit: false }
    )
    renderMap()
    await expectOnlyRenderer('renderer-static')

    services.states.states.value = {
      g: aState({ object_id: 'g', type: 'grid', state: 'PENDING', stale: true })
    }
    services.states.lastUpdate.value = 1

    expect(
      await screen.findByRole('status', {
        name: 'Livestatus could not read the objects a grid of this map adds.'
      })
    ).toBeInTheDocument()
  })
})

describe('MapView – loading / error / read-only states', () => {
  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('shows the loading spinner and no renderer while the map fetch is in flight', async () => {
    // A fetch that never settles keeps the store's loading flag set.
    vi.mocked(services.apis.mapConfig.get).mockReturnValue(new Promise<SignedMap>(() => {}))
    renderMap()
    await waitFor(() => expect(screen.getByText('Loading map…')).toBeInTheDocument())
    expect(screen.queryByTestId('renderer-static')).toBeNull()
    expect(document.querySelector('.maps-static-map-view')).toBeNull()
    expect(screen.queryByText('Map not found')).toBeNull()
  })

  it('reads as connecting, not offline, until the first states arrive', async () => {
    vi.mocked(services.apis.mapConfig.get).mockReturnValue(new Promise<SignedMap>(() => {}))
    renderMap()
    await waitFor(() => expect(screen.getByText('Connecting…')).toBeInTheDocument())
    expect(screen.queryByText('Offline')).toBeNull()
  })

  it('reports no connection for a map that could not be loaded', async () => {
    vi.mocked(services.apis.mapConfig.get).mockRejectedValue(new Error('Map vanished'))
    renderMap()
    await waitFor(() => expect(screen.getByText('Map vanished')).toBeInTheDocument())
    expect(screen.queryByText('Offline')).toBeNull()
    expect(screen.queryByText('Connecting…')).toBeNull()
  })

  it('surfaces the store error and renders no map when the fetch fails', async () => {
    vi.mocked(services.apis.mapConfig.get).mockRejectedValue(new Error('Map vanished'))
    renderMap()
    await waitFor(() => expect(screen.getByText('Map vanished')).toBeInTheDocument())
    expect(screen.queryByTestId('renderer-static')).toBeNull()
    expect(screen.queryByText('Loading map…')).toBeNull()
  })

  it('offers no settings, and no badge saying so, for a map the user may not edit', async () => {
    opensMap(newMapView('static'), {}, { can_edit: false })
    renderMap()
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Map settings' })).toBeNull()
    expect(screen.queryByText('Read-only')).toBeNull()
  })

  it('offers the settings for a map the user may edit', async () => {
    opensMap(newMapView('static'))
    renderMap()
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Map settings' })).toBeInTheDocument()
  })
})

describe('MapView – the connection list', () => {
  beforeEach(() => {
    openMapPage()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  async function opensMapAs(capabilities: Parameters<typeof fullCapabilities>[0]): Promise<void> {
    services = fakeMapsServices({}, aSession({ capabilities: fullCapabilities(capabilities) }))
    await services.auth.init()
    opensMap(newMapView('static'))
    renderMap()
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
  }

  it('is not asked for by a user who only views maps', async () => {
    await opensMapAs({ configure: false, may_edit: false })
    expect(services.apis.connections.list).not.toHaveBeenCalled()
  })

  it('is asked for by a user who may create maps', async () => {
    await opensMapAs({ configure: false, may_edit: true })
    expect(services.apis.connections.list).toHaveBeenCalled()
  })
})

describe('MapView – breadcrumb', () => {
  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('links back to the map list and ends on the open map', async () => {
    opensMap(newMapView('static'))
    renderMap()
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    expect(screen.getByRole('link', { name: 'Maps' })).toHaveAttribute(
      'href',
      services.nav.href({ view: 'home' })
    )
    expect(screen.queryByRole('link', { name: 'Map 1' })).toBeNull()
  })
})

describe('MapView – opened from the map list', () => {
  const settingsProbe = { template: '<div data-testid="settings-open" />' }

  function openMapPageWith(open: string, more = ''): void {
    window.history.replaceState({}, '', `/site/check_mk/maps.py?name=map1&open=${open}${more}`)
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  }

  function renderOpened(view: MapView, canEdit: boolean) {
    opensMap(view, {}, { can_edit: canEdit })
    const { global: provided } = provideServices(services)
    return render(MapViewComponent, {
      global: { ...provided, stubs: { ...stubs, MapSettingsModal: settingsProbe } }
    })
  }

  async function expectOpenDropped(): Promise<void> {
    await waitFor(() => expect(window.location.search).toBe('?name=map1'))
  }

  it('opens the settings and drops the request from the URL', async () => {
    openMapPageWith('settings')
    renderOpened(newMapView('static'), true)
    await waitFor(() => expect(screen.getByTestId('settings-open')).toBeInTheDocument())
    await expectOpenDropped()
  })

  it('opens the editor and drops the request from the URL', async () => {
    openMapPageWith('editor')
    renderOpened(newMapView('static'), true)
    await waitFor(() => expect(screen.getByText('Editing')).toBeInTheDocument())
    await expectOpenDropped()
  })

  it('keeps a wall a wall when it drops the request', async () => {
    openMapPageWith('settings', '&kiosk=true&rotation=noc')
    renderOpened(newMapView('static'), true)
    await waitFor(() => expect(window.location.search).toBe('?name=map1&rotation=noc&kiosk=true'))
  })

  it('opens no editor on a map whose content comes from a live query', async () => {
    openMapPageWith('editor')
    renderOpened(newMapView('flow'), true)
    await expectOnlyRenderer('renderer-flow')
    await expectOpenDropped()
    expect(screen.queryByText('Editing')).toBeNull()
  })

  it('opens no settings on a map the user may not edit', async () => {
    openMapPageWith('settings')
    renderOpened(newMapView('static'), false)
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    await expectOpenDropped()
    expect(screen.queryByTestId('settings-open')).toBeNull()
  })
})

describe('MapView – what the settings slide-in is handed', () => {
  // Ownership and sharing travel beside the signed config, not inside the
  // daemon config the canvas renders from. A settings form built from the
  // config alone reads as private and saves that back, so renaming a map
  // shared with everyone would quietly unpublish it -- and its Delete button
  // would never appear.
  let handedMap: MapRead | null

  const openSettingsTopbar = defineComponent({
    emits: ['open-settings'],
    setup(_props, { emit }) {
      return () => h('button', { onClick: () => emit('open-settings') }, 'Map settings')
    }
  })

  const settingsProbe = defineComponent({
    props: { map: { type: Object, required: true } },
    setup(props) {
      handedMap = props.map as MapRead
      return () => h('div', { 'data-testid': 'settings-open' })
    }
  })

  beforeEach(() => {
    handedMap = null
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('carries the sharing and delete rights over from the opened map', async () => {
    opensMap(newMapView('static'), {}, { owner: 'cmkadmin', public: true, can_delete: true })

    const { global: provided } = provideServices(services)
    render(MapViewComponent, {
      global: {
        ...provided,
        stubs: { ...stubs, MapViewTopbar: openSettingsTopbar, MapSettingsModal: settingsProbe }
      }
    })

    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: 'Map settings' }))

    await waitFor(() => expect(screen.getByTestId('settings-open')).toBeInTheDocument())
    expect(handedMap).toMatchObject({
      alias: 'Map 1',
      owner: 'cmkadmin',
      public: true,
      can_delete: true
    })
  })
})

describe('MapView – following a map object', () => {
  function clicking(object: MapElement) {
    return defineComponent({
      emits: ['object-click'],
      setup(_props, { emit }) {
        return () => h('button', { onClick: () => emit('object-click', object) }, 'Click object')
      }
    })
  }

  const floor = (urlTarget: string) =>
    anObject({ id: 'm1', type: 'map', map_name: 'floor-2', url_target: urlTarget })

  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('opens the map in kiosk mode but out of the rotation pool this one was opened in', async () => {
    openWall('?name=map1&kiosk=true&rotation=noc')
    opensMap(newMapView('radar'))
    const navigate = vi.spyOn(services.nav, 'navigate').mockImplementation(() => {})
    renderMap({ 'radar-map-view': clicking(floor('_self')) })

    await userEvent.click(await screen.findByRole('button', { name: 'Click object' }))

    expect(navigate).toHaveBeenCalledWith({ view: 'map', name: 'floor-2', kiosk: true })
  })

  it('keeps a wall on its map when a link leads away', async () => {
    openWall('?name=map1&kiosk=true')
    opensMap(newMapView('radar'))
    const opened: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      opened.push(this.target)
    })
    const problems = anObject({
      id: 't1',
      type: 'dyngroup',
      url: 'view.py?view_name=svcproblems',
      url_target: '_self'
    })
    renderMap({ 'radar-map-view': clicking(problems) })

    await userEvent.click(await screen.findByRole('button', { name: 'Click object' }))

    expect(opened).toEqual(['_blank'])
  })

  it('shows the rotation of a wall in kiosk mode', async () => {
    openWall('?name=map1&kiosk=true&rotation=noc')
    opensMap(newMapView('static'), { rotation_pools: ['noc'] })
    renderMap()

    await userEvent.click(await screen.findByRole('button', { name: '60s, pause rotation' }))
    expect(screen.getByRole('button', { name: 'Paused, resume rotation' })).toBeInTheDocument()
  })

  it('opens the map in a new tab when the object says so', async () => {
    opensMap(newMapView('radar'))
    const navigate = vi.spyOn(services.nav, 'navigate').mockImplementation(() => {})
    const opened: { href: string; target: string }[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      opened.push({ href: this.getAttribute('href') ?? '', target: this.target })
    })
    renderMap({ 'radar-map-view': clicking(floor('_blank')) })

    await userEvent.click(await screen.findByRole('button', { name: 'Click object' }))

    expect(navigate).not.toHaveBeenCalled()
    expect(opened).toEqual([
      { href: services.nav.href({ view: 'map', name: 'floor-2' }), target: '_blank' }
    ])
  })

  it.each([
    ['a location bundle without stored hosts', 'location', true],
    ['a static bundle without hosts', 'static', false]
  ] as const)('opens the details of %s only where hosts join it', async (_name, kind, opens) => {
    opensMap(newMapView('geo'))
    const drawer = defineComponent({
      props: { object: { type: Object, default: null } },
      setup(props) {
        return () => h('div', { 'data-testid': 'drawer' }, props.object ? 'open' : 'closed')
      }
    })
    renderMap({
      DetailDrawer: drawer,
      'geo-map-view': clicking(
        anObject({ id: 'b1', type: 'dyngroup', bundle_kind: kind, bundle_hosts: [] })
      )
    })

    await userEvent.click(await screen.findByRole('button', { name: 'Click object' }))

    expect(screen.getByTestId('drawer')).toHaveTextContent(opens ? 'open' : 'closed')
  })

  it('opens a host member as the host where only a service of it is on the map', async () => {
    opensMap(newMapView('static'), {
      objects: [
        anObject({
          id: 's1',
          type: 'service',
          host_name: 'web01',
          service_description: 'CPU load'
        })
      ]
    })
    const drawer = defineComponent({
      props: { object: { type: Object as PropType<MapElement | null>, default: null } },
      emits: ['select-host'],
      setup(props, { emit }) {
        return () =>
          h('div', [
            h('button', { onClick: () => emit('select-host', 'web01') }, 'Open member'),
            h('span', { 'data-testid': 'drawer' }, props.object?.type ?? 'closed')
          ])
      }
    })
    renderMap({ DetailDrawer: drawer })

    await userEvent.click(await screen.findByRole('button', { name: 'Open member' }))

    expect(screen.getByTestId('drawer')).toHaveTextContent('host')
  })

  it('closes the slide-in of the map it leaves', async () => {
    opensMap(newMapView('radar'))
    renderMap({
      'radar-map-view': clicking(anObject({ id: 'h1', type: 'host', host_name: 'web01' }))
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Click object' }))
    await waitFor(() => expect(screen.getByRole('link', { name: 'Map 1' })).toBeInTheDocument())

    services.nav.navigate({ view: 'map', name: 'floor-2' })

    await waitFor(() => expect(screen.queryByRole('link', { name: 'Map 1' })).toBeNull())
  })
})

const noStates: MapStates = {
  map_name: 'map1',
  states: [],
  generated_at: 1,
  connection_ok: true,
  dead_sites: [],
  folder_tree: null,
  runtime: { state_refresh_interval: 5 }
}

describe('MapView – unreachable sites', () => {
  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
    vi.mocked(services.apis.mapStates.register).mockResolvedValue({
      map_name: 'map1',
      states: [],
      generated_at: 1,
      connection_ok: true,
      dead_sites: ['remote'],
      folder_tree: null,
      runtime: { state_refresh_interval: 5 }
    })
  })

  it('tells a geo automap that the hosts of an unreachable site are missing', async () => {
    opensMap({
      type: 'geo',
      lat: 51,
      lng: 10,
      zoom: 5,
      auto_source: 'all_hosts',
      auto_filter_value: '',
      problems_only: false
    })
    renderMap()

    expect(
      await screen.findByRole('status', {
        name: 'Site unreachable: remote — its hosts are missing from the map'
      })
    ).toHaveTextContent('1 site unreachable')
  })

  it('tells a static map that the hosts of an unreachable site have no state', async () => {
    opensMap(newMapView('static'))
    renderMap()

    expect(
      await screen.findByRole('status', {
        name: 'Site unreachable: remote — its hosts show no current state'
      })
    ).toHaveTextContent('1 site unreachable')
  })

  // A wall display has no topbar, and nobody clicks on it.
  it('says it over the map in kiosk mode', async () => {
    openWall('?name=map1&kiosk=true')
    opensMap(newMapView('static'))
    renderMap()

    expect(
      await screen.findByText('Site unreachable: remote — its hosts show no current state')
    ).toBeInTheDocument()
  })
  it('tells a wall whose daemon never answered that no state is known', async () => {
    openWall('?name=map1&kiosk=true')
    vi.mocked(services.apis.mapStates.register).mockRejectedValue(new Error('Daemon unreachable'))
    vi.mocked(services.apis.mapStates.fetchStates).mockRejectedValue(
      new Error('Daemon unreachable')
    )
    opensMap(newMapView('static'))
    renderMap()

    expect(await screen.findByText('No connection — states unknown')).toBeInTheDocument()
    expect(screen.queryByText(/last known state/)).toBeNull()
  })
})

describe('MapView – saving the settings', () => {
  const automap: MapView = {
    type: 'geo',
    lat: 51,
    lng: 10,
    zoom: 5,
    auto_source: 'all_hosts',
    auto_filter_value: '',
    problems_only: false
  }

  const openSettingsTopbar = defineComponent({
    emits: ['open-settings'],
    setup(_props, { emit }) {
      return () => h('button', { onClick: () => emit('open-settings') }, 'Map settings')
    }
  })

  // Turns the map into a geo automap and saves it, as the settings form does.
  const savingSettings = defineComponent({
    emits: ['updated'],
    setup(_props, { emit }) {
      const onClick = () => {
        const map = services.maps.currentMap.value
        if (map) {
          map.view = automap
        }
        emit('updated')
      }
      return () => h('button', { onClick }, 'Save')
    }
  })

  beforeEach(() => {
    openMapPage()
    services = fakeMapsServices()
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  async function saveSettings(): Promise<void> {
    opensMap(newMapView('static'))
    const { global: provided } = provideServices(services)
    render(MapViewComponent, {
      global: {
        ...provided,
        stubs: { ...stubs, MapViewTopbar: openSettingsTopbar, MapSettingsModal: savingSettings }
      }
    })
    await waitFor(() => expect(screen.getByTestId('renderer-static')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: 'Map settings' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
  }

  it('loads the hosts of a new automap source once the map is registered again', async () => {
    let registered: () => void = () => {}
    vi.mocked(services.apis.mapStates.register).mockReturnValue(
      new Promise((resolve) => (registered = () => resolve(noStates)))
    )
    vi.mocked(services.apis.mapStates.fetchAutoObjects).mockResolvedValue([])

    await saveSettings()

    expect(services.apis.mapStates.fetchAutoObjects).not.toHaveBeenCalled()
    registered()
    await waitFor(() => expect(services.maps.autoObjects.value).toBe('loaded'))
    expect(services.apis.mapStates.fetchAutoObjects).toHaveBeenCalledWith('map1')
  })

  it('settles the hosts as failed when registering again fails', async () => {
    vi.mocked(services.apis.mapStates.register).mockRejectedValue(new Error('down'))

    await saveSettings()

    await waitFor(() => expect(services.maps.autoObjects.value).toBe('failed'))
    expect(services.apis.mapStates.fetchAutoObjects).not.toHaveBeenCalled()
  })
})
