/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
// @vitest-environment jsdom
import { render, screen } from '@testing-library/vue'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import MapsApp from '@/maps/MapsApp.vue'
import { SETTINGS_DEFAULTS } from '@/maps/services/AuthoringSettingsService'

import { aCommandSettings, aSession, fullCapabilities } from './support/services'

// The app builds its own services, so the session and the map list are answered
// at the network boundary, and the page load it hands over to is caught on
// ``window.location``.

type ListedMap = components['schemas']['MapListObject']

function listed(name: string, sortOrder: number, rotationPools: string[]): ListedMap {
  return {
    domainType: 'map',
    id: name,
    title: name,
    extensions: {
      owner: 'me',
      visibility: { publish: 'private', hide_in_monitor_menu: false },
      is_builtin: false,
      can_edit: true,
      can_delete: true,
      summary: {
        name,
        alias: name,
        connection_id: 'live_1',
        view_type: 'static',
        view: { type: 'static' },
        click_action: 'link',
        object_count: 0,
        has_grid: false,
        sort_order: sortOrder,
        rotation_pools: rotationPools
      }
    },
    links: []
  }
}

let listCalls = 0
let listFails = 0
let listedMaps: ListedMap[] = []

const server = useMswServer(
  restApiHttp.get('/domain-types/maps_session/collections/all', ({ response }) =>
    response(200).json(aSession({ user_id: 'me' }))
  ),
  restApiHttp.get('/domain-types/map/collections/all', ({ response }) => {
    listCalls += 1
    if (listCalls <= listFails) {
      return response.untyped(new HttpResponse(null, { status: 500 }))
    }
    return response(200).json({ id: 'map', domainType: 'map', value: listedMaps, links: [] })
  })
)

const originalLocation = window.location
let pageLoads: ReturnType<typeof vi.fn>

function openPage(search: string): ReturnType<typeof render> {
  const url = new URL(`http://localhost/heute/check_mk/maps.py${search}`)
  pageLoads = vi.fn()
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      href: url.href,
      origin: url.origin,
      pathname: url.pathname,
      search: url.search,
      replace: pageLoads,
      assign: vi.fn()
    }
  })
  return render(MapsApp, {
    props: { page_menu_event: 'maps-test-menu', commands: aCommandSettings(), list_layout: 'cards' }
  })
}

// The toasts teleport into the page's mount point.
beforeEach(() => {
  const app = document.createElement('div')
  app.id = 'app'
  document.body.appendChild(app)
})

afterEach(() => {
  document.getElementById('app')?.remove()
  vi.useRealTimers()
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
  listCalls = 0
  listFails = 0
  listedMaps = []
  server.resetHandlers()
})

describe('MapsApp — the address of a rotation pool', () => {
  it("loads the pool's first map in list order, kiosk mode kept, without showing the list", async () => {
    listedMaps = [listed('lab', 0, ['other']), listed('prod', 1, ['noc']), listed('db', 2, ['noc'])]
    openPage('?rotation=noc&kiosk=true')
    await vi.waitFor(() => expect(pageLoads).toHaveBeenCalled())
    expect(pageLoads).toHaveBeenCalledWith(
      '/heute/check_mk/maps.py?name=prod&rotation=noc&kiosk=true'
    )
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/Search maps/)).not.toBeInTheDocument()
  })

  it('opens the map list when the user sees no map of the pool', async () => {
    listedMaps = [listed('lab', 0, ['other'])]
    openPage('?rotation=noc')
    await vi.waitFor(() => expect(pageLoads).toHaveBeenCalled())
    expect(pageLoads).toHaveBeenCalledWith('/heute/check_mk/maps.py')
  })

  it('asks for the map list again until it comes, so a wall does not stop', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    listFails = 1
    listedMaps = [listed('prod', 0, ['noc'])]
    openPage('?rotation=noc')
    await vi.waitFor(() => expect(listCalls).toBe(1))
    await vi.waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0))
    expect(pageLoads).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(10_000)
    await vi.waitFor(() => expect(pageLoads).toHaveBeenCalled())
    expect(pageLoads).toHaveBeenCalledWith('/heute/check_mk/maps.py?name=prod&rotation=noc')
  })

  it('hands over to the login once the session ended, instead of waiting', async () => {
    let sessionCalls = 0
    server.use(
      restApiHttp.get('/domain-types/maps_session/collections/all', ({ response }) => {
        sessionCalls += 1
        return sessionCalls === 1
          ? response(200).json(aSession({ user_id: 'me' }))
          : response.untyped(new HttpResponse(null, { status: 401 }))
      }),
      restApiHttp.get('/domain-types/map/collections/all', ({ response }) =>
        response.untyped(new HttpResponse(null, { status: 401 }))
      )
    )
    openPage('?rotation=noc')
    await vi.waitFor(() => expect(window.location.assign).toHaveBeenCalled())
    expect(window.location.assign).toHaveBeenCalledWith(expect.stringContaining('login.py'))
  })

  it('stops asking for the map list once the app is gone', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    listFails = 1
    const { unmount } = openPage('?rotation=noc')
    await vi.waitFor(() => expect(listCalls).toBe(1))
    await vi.waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0))
    unmount()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(listCalls).toBe(1)
  })
})

describe('MapsApp — a view the user may not open', () => {
  it('sends a user who may configure Maps but not edit maps from the image library to the list, asking nothing of it', async () => {
    let imageCalls = 0
    server.use(
      restApiHttp.get('/domain-types/maps_session/collections/all', ({ response }) =>
        response(200).json(
          aSession({ user_id: 'me', capabilities: fullCapabilities({ may_edit: false }) })
        )
      ),
      restApiHttp.get('/domain-types/maps_settings/collections/all', ({ response }) =>
        response(200).json({
          settings: SETTINGS_DEFAULTS,
          tiles: { default_url: '', allowed_sources: [] },
          map_name: { max_length: 100 }
        })
      ),
      restApiHttp.get('/domain-types/maps_image/collections/all', ({ response }) => {
        imageCalls += 1
        return response(200).json({ images: [] })
      })
    )
    openPage('?mode=icons')
    await vi.waitFor(() => expect(pageLoads).toHaveBeenCalledWith('/heute/check_mk/maps.py'))
    // The page load is caught, so the app stays: long enough for the library to ask.
    await new Promise((resolve) => setTimeout(resolve, 200))
    expect(imageCalls).toBe(0)
    expect(screen.getByText('Loading…')).toBeInTheDocument()
  })
})
