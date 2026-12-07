/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Building map objects and states on the client.
 *
 * Several surfaces synthesise these: the BI subtree renders nodes the map never
 * stored, the radar canvas turns live states into placeable objects, the settings
 * preview fakes one of each. The server always sends every field, so the models
 * require them all — which is right for what is received and unhelpful for what
 * is built here. These fill in the same defaults the server would.
 */
import type { FolderTreeView, MapElement, MapView, ObjectState, ObjectType } from '@/maps/types/api'

/** How a grid lays out its members unless it says otherwise: NagVis' dynmap defaults. */
export const GRID_DEFAULTS = {
  grid_per_row: 30,
  grid_offset_x: 30,
  grid_offset_y: 30,
  grid_sort: 'name',
  grid_order: 'asc'
} as const

/**
 * Whether an object bound to `bound` counts the services of its hosts unless
 * told not to, as NagVis does: a host, a host group, and a dynamic group or a
 * grid of hosts. The REST API applies the same rule to what a request leaves out.
 */
export function countsHostServices(
  bound: ObjectType,
  objectTypes: 'host' | 'service' | null | undefined
): boolean {
  return (
    bound === 'host' ||
    bound === 'hostgroup' ||
    ((bound === 'dyngroup' || bound === 'grid') && objectTypes !== 'service')
  )
}

/** A map object with the defaults an unset field carries server-side. */
export function newMapElement(
  fields: Partial<MapElement> & Pick<MapElement, 'id' | 'type'>
): MapElement {
  return {
    x: 0,
    y: 0,
    url_target: '_blank',
    line_perfdata_label: 'none',
    line_weather_color: false,
    only_hard_states: false,
    recognize_services: false,
    expand_depth: 0,
    graph_embed_type: 'img',
    graph_width: 400,
    graph_height: 200,
    graph_refresh_interval: 0,
    ...GRID_DEFAULTS,
    // Both are ``| null`` on the wire: no per-object override, render with the map's defaults.
    label: null,
    display: null,
    ...fields
  }
}

/**
 * How the daemon names a service: the host it runs on, then the service.
 *
 * The maps that derive their content -- a radar map from the state stream, a
 * folder tree from the SETUP hierarchy -- have to read that grammar and write
 * it, so it is spelled out once here rather than in each of them.
 */
const SERVICE_SEPARATOR = ';'

/** The object id of a host, or of one of its services. */
export function monitoringObjectId(host: string, service: string | null): string {
  return service === null ? host : `${host}${SERVICE_SEPARATOR}${service}`
}

/** The host and service an object id names. */
export function splitMonitoringObjectId(objectId: string): {
  host: string
  service: string | null
} {
  const separator = objectId.indexOf(SERVICE_SEPARATOR)
  if (separator < 0) {
    return { host: objectId, service: null }
  }
  return { host: objectId.slice(0, separator), service: objectId.slice(separator + 1) }
}

/**
 * A monitored host or service as a map object, for the maps that have none
 * placed on them: what a click on it leads to is then the same everywhere.
 */
export function newMonitoringElement(host: string, service: string | null): MapElement {
  return newMapElement({
    id: monitoringObjectId(host, service),
    type: service === null ? 'host' : 'service',
    host_name: host,
    ...(service === null ? {} : { service_description: service }),
    z: 0
  })
}

/** A monitoring state with the defaults the daemon would have sent. */
export function newObjectState(
  fields: Partial<ObjectState> & Pick<ObjectState, 'object_id' | 'type' | 'state'>
): ObjectState {
  return {
    output: '',
    perf_data: '',
    check_command: '',
    acknowledged: false,
    in_downtime: false,
    stale: false,
    notifications_enabled: true,
    active_checks_enabled: true,
    address: '',
    alias: '',
    state_type: '',
    current_attempt: 0,
    max_attempts: 0,
    ...fields
  }
}

/** Content comes from a live query, so there is nothing on the map to arrange. */
export function derivesItsContent(view: MapView | undefined): boolean {
  return view?.type === 'flow' || view?.type === 'radar' || view?.type === 'foldertree'
}

/** A geo map that populates itself from the hosts' own coordinates. */
export function hasAutoSource(view: MapView | undefined): boolean {
  return view?.type === 'geo' && !!view.auto_source
}

/**
 * The view a map of the given type starts with, matching the server's own
 * defaults for every field so a map created here and one created through the API
 * render identically.
 */
export function newMapView(mapType: 'foldertree'): FolderTreeView
export function newMapView(mapType: string): MapView
export function newMapView(mapType: string): MapView {
  switch (mapType) {
    case 'geo':
      return {
        type: 'geo',
        lat: 51.0,
        lng: 10.0,
        zoom: 5,
        auto_filter_value: '',
        problems_only: false
      }
    case 'radar':
      return { type: 'radar', filter: 'hostgroup', filter_value: '', problems_only: false }
    case 'flow':
      return { type: 'flow', positions: {}, host_layout: 'tree', problems_only: false }
    case 'foldertree':
      return {
        type: 'foldertree',
        root_folder: '',
        sites: [],
        show_empty_folders: true,
        show_services: false,
        only_hard_states: false,
        default_view: 'map',
        default_expand_depth: 1,
        problems_severity: 'any',
        problems_only: false
      }
    case 'presentation':
      // A slide stage with the daemon's defaults; elements are added on the canvas.
      return {
        type: 'presentation',
        width: 1920,
        height: 1080,
        theme: 'midnight',
        elements: [],
        problems_only: false
      }
    default:
      return { type: 'static', problems_only: false }
  }
}

/** *view* with the defaults of what it leaves out, as the daemon reads it. */
export function withViewDefaults<V extends MapView>(view: V): V {
  return { ...newMapView(view.type), ...view }
}
