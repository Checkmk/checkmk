/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import {
  flowViewData,
  formFromMap,
  geoViewOutOfRange,
  hiddenMetadataFields,
  initialGeoView,
  metadataFormData,
  metadataOverridesFrom,
  previewPatch,
  viewFromForm,
  withStoredFlowFields
} from '@/maps/map/edit/settings/settingsForm'
import type { FlowView, HostLayout, MapRead, MapView } from '@/maps/types/api'

import { newMapView } from '../../../support/fixtures'

function aMapRead(overrides: Partial<MapRead> = {}): MapRead {
  return {
    name: 'net-overview',
    alias: 'Network Overview',
    icon_size: null,
    connection_id: 'local',
    view_type: 'static',
    view: newMapView('static'),
    object_count: 0,
    rotation_interval: 0,
    rotation_pools: [],
    sort_order: 0,
    click_action: 'link',
    can_delete: true,
    public: false,
    ...overrides
  }
}

function geoMap(view: Partial<MapView> = {}): MapRead {
  return aMapRead({
    view_type: 'geo',
    view: { ...newMapView('geo'), lat: 48.1, lng: 11.6, zoom: 9, ...view } as MapView
  })
}

describe('initialGeoView', () => {
  it("prefers the parent map's current view over the stored one", () => {
    expect(initialGeoView(geoMap(), { lat: 1, lng: 2, zoom: 3 })).toEqual({
      lat: 1,
      lng: 2,
      zoom: 3
    })
  })

  it('falls back to the stored view, then to a default', () => {
    expect(initialGeoView(geoMap(), null)).toEqual({ lat: 48.1, lng: 11.6, zoom: 9 })
    expect(initialGeoView(aMapRead(), null)).toEqual({ lat: 51, lng: 10, zoom: 5 })
  })
})

describe('formFromMap', () => {
  it('joins the folder-tree sites into the wire shape', () => {
    const map = aMapRead({
      view_type: 'foldertree',
      view: { ...newMapView('foldertree'), sites: ['heute', 'remote'] } as MapView
    })
    expect(formFromMap(map, null).ft_sites).toBe('heute, remote')
  })

  it('reads the type-specific fields of the view the map actually has', () => {
    const form = formFromMap(geoMap({ tile_url: 'https://tiles/{z}' } as Partial<MapView>), null)
    expect(form).toMatchObject({
      map_type: 'geo',
      geo_tile_url: 'https://tiles/{z}',
      radar_filter: 'hostgroup'
    })
  })
})

describe('geoViewOutOfRange', () => {
  const form = (lat: number, lng: number, zoom: number) => ({
    ...formFromMap(geoMap(), null),
    geo_lat: lat,
    geo_lng: lng,
    geo_zoom: zoom
  })

  it('accepts a view at its bounds', () => {
    expect(geoViewOutOfRange(form(-90, 180, 18))).toEqual([])
  })

  it('names every field a map could not open on', () => {
    expect(geoViewOutOfRange(form(999, -500, 25))).toEqual(['lat', 'lng', 'zoom'])
  })

  it('takes an emptied field or a fractional zoom as out of range', () => {
    expect(geoViewOutOfRange(form(Number.NaN, 10, 4.5))).toEqual(['lat', 'zoom'])
  })

  // What an emptied number input hands the v-model, despite the field's type.
  it('takes an empty string as out of range, not as 0', () => {
    expect(geoViewOutOfRange(form('' as unknown as number, 10, 5))).toEqual(['lat'])
  })
})

describe('viewFromForm', () => {
  it('carries only the picked type’s own fields', () => {
    const form = formFromMap(geoMap(), null)
    expect(viewFromForm(form, {})).toEqual({
      type: 'geo',
      lat: 48.1,
      lng: 11.6,
      zoom: 9,
      auto_source: null,
      auto_filter_value: '',
      tile_url: null,
      tile_saturate: null,
      problems_only: false
    })
  })

  it('splits the folder-tree sites back apart, dropping the blanks', () => {
    const form = formFromMap(
      aMapRead({ view_type: 'foldertree', view: newMapView('foldertree') }),
      null
    )
    form.ft_sites = ' heute , , remote '
    expect(viewFromForm(form, {}).sites).toEqual(['heute', 'remote'])
  })

  it('reads a flow view out of its own FormSpec bag', () => {
    const form = formFromMap(aMapRead({ view_type: 'flow', view: newMapView('flow') }), null)
    expect(
      viewFromForm(form, { root: '  web01  ', child_layers: 2, host_layout: 'network' })
    ).toMatchObject({
      type: 'flow',
      root: 'web01',
      child_layers: 2,
      parent_layers: null,
      host_layout: 'network'
    })
  })

  it('refuses a host layout the form spec did not resolve', () => {
    const form = formFromMap(aMapRead({ view_type: 'flow', view: newMapView('flow') }), null)
    expect(() => viewFromForm(form, { host_layout: '9f86d081' })).toThrow()
  })

  it('gives a static map nothing but its problems filter', () => {
    expect(viewFromForm(formFromMap(aMapRead(), null), {})).toEqual({
      type: 'static',
      problems_only: false
    })
  })

  it('keeps the Livestatus filter of a radar of all hosts only', () => {
    const form = formFromMap(aMapRead({ view_type: 'radar', view: newMapView('radar') }), null)
    form.radar_object_filter = 'Filter: name ~ ^web'

    form.radar_filter = 'all_hosts'
    expect(viewFromForm(form, {}).object_filter).toBe('Filter: name ~ ^web')
    form.radar_filter = 'hostgroup'
    expect(viewFromForm(form, {}).object_filter).toBeNull()
  })

  it.each(['static', 'geo', 'radar', 'flow', 'foldertree'] as const)(
    'keeps the problems filter of a %s map',
    (type) => {
      const view = { ...newMapView(type), problems_only: true } as MapView
      const form = formFromMap(aMapRead({ view_type: type, view }), null)
      expect(form.problems_only).toBe(true)
      expect(viewFromForm(form, { host_layout: 'tree' })).toMatchObject({
        type,
        problems_only: true
      })
    }
  )
})

describe('withStoredFlowFields', () => {
  const stored = (hostLayout: HostLayout): FlowView => ({
    type: 'flow',
    host_layout: hostLayout,
    service_layout: 'donut',
    positions: { web01: { x: 1, y: 2 } },
    problems_only: false
  })

  it('keeps where the operator put the hosts in the same host layout', () => {
    expect(withStoredFlowFields({ host_layout: 'tree' }, stored('tree'))).toEqual({
      host_layout: 'tree',
      service_layout: 'donut',
      positions: { web01: { x: 1, y: 2 } }
    })
  })

  it('drops where the operator put the hosts when the host layout changes', () => {
    expect(withStoredFlowFields({ host_layout: 'tree' }, stored('network')).positions).toEqual({})
  })
})

describe('flowViewData', () => {
  it('leaves out what the map does not set, so it reads as "use the default"', () => {
    const map = aMapRead({
      view_type: 'flow',
      view: { ...newMapView('flow'), root: 'web01', child_layers: null } as MapView
    })
    expect(flowViewData(map)).toEqual({ root: 'web01', host_layout: 'tree' })
  })
})

describe('metadataFormData', () => {
  it('omits an unset optional field rather than sending an empty override', () => {
    const data = metadataFormData(aMapRead({ icon_size: null }))
    expect(data).not.toHaveProperty('icon_size')
    expect(data).not.toHaveProperty('hover_template')
  })

  it('reshapes the two fields whose form and wire shapes differ', () => {
    expect(metadataFormData(aMapRead({ rotation_interval: 30 })).rotation_interval).toEqual([
      'own',
      30
    ])
    expect(metadataFormData(aMapRead({ rotation_interval: 0 })).rotation_interval).toEqual([
      'default',
      null
    ])
    expect(metadataFormData(aMapRead({ click_action: 'none' })).click_action).toBe(false)
  })
})

describe('metadataOverridesFrom', () => {
  it('names an absent optional field as no override', () => {
    const overrides = metadataOverridesFrom({ alias: 'Network Overview' })

    expect(overrides.icon_size).toBeNull()
    expect(overrides.hover_template).toBeNull()
    expect(overrides.context_template).toBeNull()
  })
})

describe('hiddenMetadataFields', () => {
  it('hides the popups and labels a radar map has no objects to show them on', () => {
    expect([...hiddenMetadataFields('radar')]).toEqual([
      'hover_template',
      'context_template',
      'label_visibility',
      'label_template'
    ])
  })

  it('hides the label settings of a flow map, which draws no object labels', () => {
    expect([...hiddenMetadataFields('flow')]).toEqual(['label_visibility', 'label_template'])
  })

  it('hides everything about icons where nothing is placed by coordinate', () => {
    expect(hiddenMetadataFields('foldertree')).toContain('icon_size')
    expect(hiddenMetadataFields('presentation')).toContain('click_action')
  })

  it('hides nothing on a static map', () => {
    expect(hiddenMetadataFields('static').size).toBe(0)
  })
})

describe('previewPatch', () => {
  it('leaves the view out for a presentation, whose slides own it', () => {
    const map = aMapRead({ view_type: 'presentation', view: newMapView('presentation') })
    const patch = previewPatch(formFromMap(map, null), {}, {}, map.alias)
    expect(patch).not.toHaveProperty('view')
    expect(patch.alias).toBe('Network Overview')
  })

  it('prefers what the FormSpec holds over the map it was opened on', () => {
    const patch = previewPatch(
      formFromMap(aMapRead(), null),
      { alias: 'Edited', icon_size: 48 },
      {},
      'Network Overview'
    )
    expect(patch).toMatchObject({ alias: 'Edited', icon_size: 48 })
  })
})
