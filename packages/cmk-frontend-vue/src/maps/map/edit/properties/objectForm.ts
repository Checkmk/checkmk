/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import {
  GRID_MEMBER_LIMIT,
  GRID_OFFSET_MAX,
  gridLabelSpacingFor,
  gridLayout
} from '@/maps/map/static/gridMembers'
import type {
  LinePerfdataLabel,
  MapElement,
  MapViewType,
  MonitoredObjectType,
  ObjectType
} from '@/maps/types/api'
import { leavesOutMembers } from '@/maps/utils/memberFilter'
import { countsHostServices } from '@/maps/utils/model'

/**
 * How a label is aligned. The wire model also knows 'justify', which the card
 * does not offer but must not drop from an object that carries it.
 */
type LabelAlign = NonNullable<NonNullable<MapElement['label']>['align']> | null

/** Defaults an object inherits from the map it sits on. */
export interface ObjectFormDefaults {
  /** The map's stacking default, used for an object that carries no z. */
  z: number
}

/**
 * Every property the card can edit, with the gaps in a map object filled in.
 *
 * The wire model omits what is unset, but a form field cannot bind to
 * ``undefined`` — so the form is total and ``updatesFromForm`` turns the
 * emptiness back into the nulls the API expects.
 */
export interface ObjectForm {
  connection_id: string
  host_name: string
  service_description: string
  group_name: string
  map_name: string
  aggregation_id: string
  object_types: 'host' | 'service'
  object_filter: string
  expand_depth: number
  grid_per_row: number
  grid_offset_x: number
  grid_offset_y: number
  grid_sort: 'name' | 'state'
  grid_order: 'asc' | 'desc'
  line_style: string | null
  line_color: string | null
  line_color_border: string | null
  line_width: number | undefined
  line_perfdata_label: LinePerfdataLabel
  line_weather_color: boolean
  /** What a line shows the state of; meaningless for anything else. */
  line_object_type: MonitoredObjectType
  label: {
    show: boolean
    text: string
    x: number
    y: number
    size: number
    color: string
    background: string
    align: LabelAlign
  }
  label_border: string | null
  label_maxlen: number | undefined
  textbox_background: string | null
  textbox_border: string | null
  textbox_width: number | undefined
  textbox_height: number | undefined
  graph_url: string
  graph_embed_type: 'img' | 'iframe'
  graph_width: number
  graph_height: number
  graph_refresh_interval: number
  graph_metric: string[]
  graph_id: string | null
  graph_time_window: number
  display: {
    mode: 'icon' | 'text' | 'gadget'
    image: string
    image_size: number | undefined
    gadget_type: string
    gadget_metric: string
    text_color: string | null
    state_border: boolean
    state_background: boolean
  }
  weathermap_metric: string
  weathermap_metric_out: string
  only_hard_states: boolean
  recognize_services: boolean
  exclude_members: string
  exclude_member_states: string
  url: string
  url_target: string
  hover_url: string
  hover_template: string
  context_template: string
  x: number
  y: number
  lat: number
  lng: number
  z: number
  x2: number
  y2: number
}

const DEFAULT_LABEL_SIZE = 11
const DEFAULT_LABEL_COLOR = '#ffffff'
const DEFAULT_GRAPH_WIDTH = 400
const DEFAULT_GRAPH_HEIGHT = 200
const DEFAULT_GRAPH_TIME_WINDOW = 60
/** How far a new line reaches when the object carries no end point yet. */
const LINE_DEFAULT_LENGTH = 150

const STATEFUL_TYPES: ReadonlySet<ObjectType> = new Set([
  'host',
  'service',
  'hostgroup',
  'servicegroup',
  'dyngroup',
  'grid'
])

/** Whether an object bound to `bound` offers the hard-state option. */
export function hasStateOptions(bound: ObjectType): boolean {
  return STATEFUL_TYPES.has(bound)
}

/** Whether the object is bound by a Livestatus filter; a geo map bundle is bound by its members. */
export function takesFilter(bound: ObjectType, object: MapElement): boolean {
  return bound === 'grid' || (bound === 'dyngroup' && !object.bundle_kind)
}

/** What the object stands for: a line, the object type it shows the state of. */
export function boundTypeOf(form: ObjectForm, object: MapElement): ObjectType {
  return object.type === 'line' ? form.line_object_type : object.type
}

function gridFormFields(object: MapElement) {
  const layout = gridLayout(object)
  return {
    grid_per_row: layout.perRow,
    grid_offset_x: layout.offsetX,
    grid_offset_y: layout.offsetY,
    grid_sort: layout.sort,
    grid_order: layout.order
  }
}

/** The object as the form sees it. */
export function formFromObject(object: MapElement, defaults: ObjectFormDefaults): ObjectForm {
  return {
    connection_id: object.connection_id ?? '',
    host_name: object.host_name ?? '',
    service_description: object.service_description ?? '',
    group_name: object.group_name ?? '',
    map_name: object.map_name ?? '',
    aggregation_id: object.aggregation_id ?? '',
    object_types: object.object_types ?? 'host',
    object_filter: object.object_filter ?? '',
    expand_depth: object.expand_depth ?? 0,
    ...gridFormFields(object),
    line_style: object.line_style ?? null,
    line_color: object.line_color ?? null,
    line_color_border: object.line_color_border ?? null,
    line_width: object.line_width ?? undefined,
    line_perfdata_label: object.line_perfdata_label ?? 'none',
    line_weather_color: object.line_weather_color ?? false,
    line_object_type: object.line_object_type ?? (object.service_description ? 'service' : 'host'),
    label: {
      show: object.label?.show ?? false,
      text: object.label?.text ?? '',
      x: object.label?.x ?? 0,
      y: object.label?.y ?? 0,
      size: object.label?.size ?? DEFAULT_LABEL_SIZE,
      color: object.label?.color ?? DEFAULT_LABEL_COLOR,
      background: object.label?.background ?? 'transparent',
      align: object.label?.align ?? null
    },
    label_border: object.label_border ?? null,
    label_maxlen: object.label_maxlen ?? undefined,
    textbox_background: object.textbox_background ?? null,
    textbox_border: object.textbox_border ?? null,
    textbox_width: object.textbox_width ?? undefined,
    textbox_height: object.textbox_height ?? undefined,
    graph_url: object.graph_url ?? '',
    graph_embed_type: object.graph_embed_type ?? 'img',
    graph_width: object.graph_width ?? DEFAULT_GRAPH_WIDTH,
    graph_height: object.graph_height ?? DEFAULT_GRAPH_HEIGHT,
    graph_refresh_interval: object.graph_refresh_interval ?? 0,
    graph_metric: object.graph_metric ?? [],
    graph_id: object.graph_id ?? null,
    graph_time_window: object.graph_time_window ?? DEFAULT_GRAPH_TIME_WINDOW,
    display: {
      mode: object.display?.mode ?? 'icon',
      image: object.display?.image ?? '',
      image_size: object.display?.image_size ?? undefined,
      gadget_type: object.display?.gadget_type ?? 'gauge',
      gadget_metric: object.display?.gadget_metric ?? '',
      text_color: object.display?.text_color ?? null,
      state_border: object.display?.state_border ?? false,
      state_background: object.display?.state_background ?? false
    },
    weathermap_metric: object.weathermap_metric ?? '',
    weathermap_metric_out: object.weathermap_metric_out ?? '',
    only_hard_states: object.only_hard_states ?? false,
    recognize_services: object.recognize_services ?? false,
    exclude_members: object.exclude_members ?? '',
    exclude_member_states: object.exclude_member_states ?? '',
    url: object.url ?? '',
    url_target: object.url_target ?? '_blank',
    hover_url: object.hover_url ?? '',
    hover_template: object.hover_template ?? '',
    context_template: object.context_template ?? '',
    x: object.x ?? 0,
    y: object.y ?? 0,
    lat: object.lat ?? 0,
    lng: object.lng ?? 0,
    z: object.z ?? defaults.z,
    x2: object.x2 ?? object.x + LINE_DEFAULT_LENGTH,
    y2: object.y2 ?? object.y
  }
}

const GRID_ORDER_CHOICES = ['name', 'state', 'state_desc'] as const
/**
 * How a grid orders its objects, as one choice: NagVis' dynmap_order turns
 * only a sort by state around.
 */
export type GridOrderChoice = (typeof GRID_ORDER_CHOICES)[number]

export function isGridOrderChoice(value: string): value is GridOrderChoice {
  return (GRID_ORDER_CHOICES as readonly string[]).includes(value)
}

export function gridOrderChoice(
  form: Pick<ObjectForm, 'grid_sort' | 'grid_order'>
): GridOrderChoice {
  if (form.grid_sort !== 'state') {
    return 'name'
  }
  return form.grid_order === 'desc' ? 'state_desc' : 'state'
}

export function gridSortAndOrder(
  choice: GridOrderChoice
): Pick<ObjectForm, 'grid_sort' | 'grid_order'> {
  return {
    grid_sort: choice === 'name' ? 'name' : 'state',
    grid_order: choice === 'state_desc' ? 'desc' : 'asc'
  }
}

/**
 * The patch to send for an edited object.
 *
 * Only what the object's own type can carry is included: a hostname on a
 * textbox, or line coordinates on a geo map object, would be stored and then
 * silently ignored by every renderer. Empty strings become null so that
 * clearing a field really unsets it rather than storing "". A cleared number
 * field holds "" too (a native number input's v-model keeps it), so an
 * optional one becomes null and any other one keeps what the object stores.
 */
export function updatesFromForm(
  form: ObjectForm,
  object: MapElement,
  mapType: MapViewType | undefined
): Record<string, unknown> {
  const type = object.type
  const updates: Record<string, unknown> = {
    connection_id: form.connection_id || null,
    // A graph or a line has no icon, and a stored display block would outlive
    // a later type change.
    display:
      type === 'graph' || type === 'line'
        ? null
        : {
            mode: form.display.mode,
            // Text only draws neither, and keeps no field to change them in.
            image: form.display.mode === 'text' ? null : form.display.image || null,
            image_size:
              form.display.mode === 'text' ? null : optionalNumber(form.display.image_size),
            gadget_type: form.display.mode === 'gadget' ? form.display.gadget_type : null,
            gadget_metric:
              form.display.mode === 'gadget' ? form.display.gadget_metric || null : null,
            text_color: form.display.mode === 'text' ? form.display.text_color || null : null,
            state_border: form.display.mode === 'text' && form.display.state_border,
            state_background: form.display.mode === 'text' && form.display.state_background
          },
    label: {
      show: form.label.show,
      text: form.label.text || null,
      x: numberOr(form.label.x, object.label?.x),
      y: numberOr(form.label.y, object.label?.y),
      size: numberOr(form.label.size, object.label?.size),
      color: form.label.color,
      background: form.label.background,
      align: form.label.align
    },
    label_border: form.label_border || null,
    label_maxlen: optionalNumber(form.label_maxlen),
    textbox_background: form.textbox_background || null,
    textbox_border: form.textbox_border || null,
    textbox_width: optionalNumber(form.textbox_width),
    textbox_height: optionalNumber(form.textbox_height),
    graph_url: form.graph_url || null,
    graph_embed_type: form.graph_embed_type,
    graph_width: numberOr(form.graph_width, object.graph_width),
    graph_height: numberOr(form.graph_height, object.graph_height),
    graph_refresh_interval: numberOr(form.graph_refresh_interval, object.graph_refresh_interval),
    graph_metric: form.graph_metric.length ? form.graph_metric : null,
    graph_id: form.graph_id || null,
    graph_time_window: form.graph_time_window,
    line_style: form.line_style,
    line_color: form.line_color || null,
    line_color_border: form.line_color_border || null,
    line_width: optionalNumber(form.line_width),
    line_perfdata_label: form.line_perfdata_label,
    line_weather_color: form.line_weather_color,
    url: form.url || null,
    url_target: form.url_target,
    hover_url: form.hover_url || null,
    hover_template: form.hover_template || null,
    context_template: form.context_template || null,
    exclude_members: form.exclude_members || null,
    exclude_member_states: form.exclude_member_states || null,
    z: numberOr(form.z, object.z)
  }

  // A line is bound like the object it shows; switching what that is drops the
  // binding it had before. A host stays implied by its name, so a line left
  // without one stays a plain line; a service is stored, so one still without
  // its description reopens as the service it was meant to be.
  const bound = boundTypeOf(form, object)
  // A pattern kept elsewhere would do nothing, then apply again on switching back.
  if (!leavesOutMembers(bound, form.object_types)) {
    Object.assign(updates, { exclude_members: null, exclude_member_states: null })
  }
  if (type === 'line') {
    Object.assign(updates, {
      line_object_type: bound === 'host' ? null : bound,
      host_name: null,
      service_description: null,
      group_name: null,
      map_name: null,
      aggregation_id: null,
      object_types: null,
      object_filter: null,
      only_hard_states: false,
      recognize_services: false
    })
  }

  if (bound === 'host' || bound === 'service') {
    updates.host_name = form.host_name || null
  }
  if (hasStateOptions(bound)) {
    updates.only_hard_states = form.only_hard_states
  }
  if (countsHostServices(bound, form.object_types)) {
    updates.recognize_services = form.recognize_services
  } else if (bound === 'grid') {
    // A grid of services refuses to count services.
    updates.recognize_services = false
  }
  if (bound === 'service') {
    updates.service_description = form.service_description || null
  }
  if (type === 'graph') {
    updates.host_name = form.host_name || null
    updates.service_description = form.service_description || null
  }
  if (bound === 'hostgroup' || bound === 'servicegroup') {
    updates.group_name = form.group_name || null
  }
  if (bound === 'map') {
    updates.map_name = form.map_name || null
  }
  if (bound === 'aggregation') {
    updates.aggregation_id = form.aggregation_id || null
  }
  if (type === 'aggregation') {
    updates.expand_depth = numberOr(form.expand_depth, object.expand_depth ?? 0)
  }
  if (takesFilter(bound, object)) {
    updates.object_types = form.object_types
    updates.object_filter = form.object_filter || null
  }
  if (type === 'grid') {
    // Out of range, the whole map would no longer save.
    const clamp = (value: number, low: number, high: number) =>
      Math.min(high, Math.max(low, Math.round(value)))
    const layout = gridLayout(object)
    Object.assign(updates, {
      grid_per_row: clamp(numberOr(form.grid_per_row, layout.perRow), 1, GRID_MEMBER_LIMIT),
      grid_offset_x: clamp(numberOr(form.grid_offset_x, layout.offsetX), 0, GRID_OFFSET_MAX),
      grid_offset_y: clamp(numberOr(form.grid_offset_y, layout.offsetY), 0, GRID_OFFSET_MAX),
      grid_sort: form.grid_sort,
      grid_order: form.grid_order
    })
  }

  if (type === 'line') {
    // Perfdata labels and weather colouring read a metric, which only a service
    // has; it is stored exactly while one of them is on.
    if (bound !== 'service') {
      updates.line_perfdata_label = 'none'
      updates.line_weather_color = false
    } else if (form.line_perfdata_label !== 'none' || form.line_weather_color) {
      updates.weathermap_metric = form.weathermap_metric || null
      // The outbound metric is the second direction of the first one; on its
      // own it would colour the inbound half from an arbitrary metric.
      updates.weathermap_metric_out = (form.weathermap_metric && form.weathermap_metric_out) || null
    }
    if (mapType !== 'geo') {
      updates.x = numberOr(form.x, object.x)
      updates.y = numberOr(form.y, object.y)
      updates.x2 = numberOr(form.x2, object.x2)
      updates.y2 = numberOr(form.y2, object.y2)
    }
  } else if (mapType === 'geo') {
    updates.lat = numberOr(form.lat, object.lat)
    updates.lng = numberOr(form.lng, object.lng)
  } else {
    updates.x = numberOr(form.x, object.x)
    updates.y = numberOr(form.y, object.y)
  }

  return updates
}

function isNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

/** A number field's value, ``null`` when emptied. */
export function optionalNumber(value: number | undefined): number | null {
  return isNumber(value) ? value : null
}

type GridSpacing = Pick<ObjectForm, 'grid_offset_x' | 'grid_offset_y'>

/** The spacing a grid had before the dialog widened it for its label, and after. */
export interface GridLabelRoom {
  before: GridSpacing
  after: GridSpacing
}

/**
 * Widens a grid for its label, as the form now shows it; what the grid already
 * gives, an emptied field meaning the stored spacing, is never narrowed.
 */
export function makeGridLabelRoom(
  form: ObjectForm,
  grid: MapElement,
  iconSize: number
): GridLabelRoom {
  const before = spacingOf(form)
  const room = gridLabelSpacingFor(iconSize, numberOr(form.label.size, DEFAULT_LABEL_SIZE))
  const layout = gridLayout(grid)
  form.grid_offset_x = Math.max(numberOr(form.grid_offset_x, layout.offsetX), room.grid_offset_x)
  form.grid_offset_y = Math.max(numberOr(form.grid_offset_y, layout.offsetY), room.grid_offset_y)
  return { before, after: spacingOf(form) }
}

/**
 * Takes back the widening for a label shown no longer, unless the spacing was
 * set by hand since.
 */
export function takeBackGridLabelRoom(form: ObjectForm, room: GridLabelRoom): void {
  if (sameGridSpacing(spacingOf(form), room.after)) {
    Object.assign(form, room.before)
  }
}

/** Whether two spacings of a grid are the same. */
export function sameGridSpacing(a: GridSpacing, b: GridSpacing): boolean {
  return a.grid_offset_x === b.grid_offset_x && a.grid_offset_y === b.grid_offset_y
}

function spacingOf(form: ObjectForm): GridSpacing {
  return { grid_offset_x: form.grid_offset_x, grid_offset_y: form.grid_offset_y }
}

function numberOr<T>(value: number, stored: T): number | T {
  return isNumber(value) ? value : stored
}

/**
 * Whether the form still needs a metric before it can be saved: weather
 * colouring has nothing to colour a line by without one.
 */
export function weatherColorNeedsMetric(form: ObjectForm, object: MapElement): boolean {
  return (
    object.type === 'line' &&
    form.line_object_type === 'service' &&
    form.line_weather_color &&
    !form.weathermap_metric.trim()
  )
}
