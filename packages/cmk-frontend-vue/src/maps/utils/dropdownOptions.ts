/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type usei18n from 'cmk-ui-library/lib/i18n'
import { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'

import { GRID_MAX_PER_MAP, type GridOffer, gridMembersOf } from '@/maps/map/static/gridMembers'
import type {
  MapElement,
  MapViewType,
  MonitoredObjectType,
  ObjectState,
  ObjectType
} from '@/maps/types/api'
import { getEffectiveObjectType, getMapElementName, mapElementCaption } from '@/maps/utils/naming'
import { LINE_STYLES } from '@/maps/utils/objectOptions'
import { captionText } from '@/maps/utils/template'

/**
 * The ``_t`` a component hands to a helper. Gettext extraction only sees literal
 * ``_t('…')`` call sites, so a helper takes the translator rather than
 * translating a dynamic key itself.
 */
export type TranslateFn = ReturnType<typeof usei18n>['_t']
export type PluralTranslateFn = ReturnType<typeof usei18n>['_tn']

// Maps backend ``name`` → translated title. The backend ships english
// titles too (used for FormSpec dropdowns where translations don't run),
// but the per-object EditPanel reads through this map so existing
// translations keep working. Unknown names fall back to the backend
// title — that means a new style added in the registry shows up
// immediately, just untranslated until someone adds an entry here.
function lineStyleTitles(_t: TranslateFn): Record<string, TranslatedString> {
  return {
    plain: _t('Simple line'),
    dashed: _t('Dashed'),
    arrow_end: _t('Arrow →'),
    arrow_start: _t('Arrow ←'),
    arrow_both: _t('Double arrow ↔'),
    arrow_inward: _t('Double arrow (middle) →←')
  }
}

/**
 * What an object type is called where a person reads it: the add-object picker,
 * the toolbar beside a selection, the delete confirmation.
 *
 * One table for all of them, because the wire name (``dyngroup``,
 * ``cmk_label``) is not something to put in front of an operator.
 */
export function objectTypeLabel(type: ObjectType, _t: TranslateFn): TranslatedString {
  const titles: Record<ObjectType, TranslatedString> = {
    host: _t('Host'),
    service: _t('Service'),
    hostgroup: _t('Host group'),
    servicegroup: _t('Service group'),
    dyngroup: _t('Dynamic group'),
    map: _t('Map link'),
    aggregation: _t('BI aggregation'),
    line: _t('Line'),
    textbox: _t('Textbox'),
    image: _t('Image'),
    graph: _t('Graph'),
    cmk_label: _t('Checkmk label'),
    grid: _t('Grid'),
    // The flow map's synthetic per-site node: never placed, but it reaches the
    // same labelling as any other object the operator can click.
    site: _t('Site')
  }
  return titles[type]
}

/**
 * What a map object is called on screen: its own name, or — when it has none —
 * what kind of thing it is.
 *
 * A dynamic group never carries a name, and a graph or line need not be bound
 * to anything, so "Dynamic group" is the honest caption for them. The object id
 * is not: it is storage, and it is what these read as without this.
 */
export function objectDisplayName(object: MapElement, _t: TranslateFn): TranslatedString {
  const name = getMapElementName(object)
  return name === null ? objectTypeLabel(getEffectiveObjectType(object), _t) : untranslated(name)
}

/** The translators the texts that count things need. */
export interface I18n {
  _t: TranslateFn
  _tn: PluralTranslateFn
}

// A grid counts what it shows among the map's objects; before its first states
// arrive, or while its filter matches nothing, it is asked about by its type.
export function gridMemberCount(object: MapElement, objects: readonly MapElement[]): number {
  return object.type === 'grid' ? gridMembersOf(objects, object.id).length : 0
}

/**
 * The heading of the dialog that asks before an object is removed: what kind of
 * thing it is and, when it has one, which; for a grid, how many of the map's
 * ``objects`` leave with it.
 */
export function objectDeleteTitle(
  object: MapElement,
  { _t, _tn }: I18n,
  objects: readonly MapElement[]
): TranslatedString {
  const n = gridMemberCount(object, objects)
  if (n > 0) {
    return object.object_types === 'service'
      ? _tn('Delete the grid of %{n} service?', 'Delete the grid of %{n} services?', n, { n })
      : _tn('Delete the grid of %{n} host?', 'Delete the grid of %{n} hosts?', n, { n })
  }
  const type = objectTypeLabel(getEffectiveObjectType(object), _t)
  const name = getMapElementName(object)
  return name === null
    ? _t('Delete %{type}?', { type })
    : _t('Delete %{type} "%{name}"?', { type, name })
}

/**
 * What deleting several of the map's ``objects`` at once takes along beyond
 * them: the objects the grids among them show; nothing without a grid.
 */
export function gridsDeletedAlong(
  deleted: readonly MapElement[],
  { _tn }: I18n,
  objects: readonly MapElement[]
): TranslatedString | undefined {
  const n = deleted.reduce((sum, object) => sum + gridMemberCount(object, objects), 0)
  return n > 0
    ? _tn(
        'The %{n} object shown by grids among them goes too.',
        'The %{n} objects shown by grids among them go too.',
        n,
        { n }
      )
    : undefined
}

/** The notice, offering to undo it, that an object was removed from ``objects``. */
export function objectDeletedText(
  object: MapElement,
  { _t, _tn }: I18n,
  objects: readonly MapElement[]
): TranslatedString {
  const n = gridMemberCount(object, objects)
  if (n > 0) {
    return object.object_types === 'service'
      ? _tn('Deleted the grid of %{n} service', 'Deleted the grid of %{n} services', n, { n })
      : _tn('Deleted the grid of %{n} host', 'Deleted the grid of %{n} hosts', n, { n })
  }
  const type = objectTypeLabel(getEffectiveObjectType(object), _t)
  const name = getMapElementName(object)
  return name === null
    ? _t('Deleted %{type}', { type })
    : _t('Deleted %{type} "%{name}"', { type, name })
}

/**
 * The caption under a map object's icon: what it shows, or what kind of thing
 * it is when it shows nothing.
 *
 * Same reasoning as ``objectDisplayName``, on the shorter name the caption
 * uses — a dynamic group and an unbound graph would read as their storage id.
 */
export function objectCaption(
  object: MapElement,
  state: ObjectState | undefined,
  _t: TranslateFn,
  template: string | null = null
): string {
  return (
    mapElementCaption(object, captionText(object, state, template)) ??
    objectTypeLabel(object.type, _t)
  )
}

/**
 * The types the add-object panel offers, in the order it offers them. Only a
 * static map lays out a grid; one that holds as many as it takes shows why it
 * takes no further one.
 */
export function placeableObjectTypes(
  _t: TranslateFn,
  grid: GridOffer
): { name: ObjectType | null; title: TranslatedString }[] {
  const placeable: ObjectType[] = [
    'host',
    'service',
    'hostgroup',
    'servicegroup',
    'dyngroup',
    'map',
    'aggregation',
    'line',
    'textbox',
    'image',
    'graph',
    ...(grid === 'offered' ? (['grid'] as const) : [])
  ]
  return [
    ...placeable.map((name) => ({ name, title: objectTypeLabel(name, _t) })),
    ...(grid === 'full'
      ? [{ name: null, title: _t('Grid (a map takes at most %{n})', { n: GRID_MAX_PER_MAP }) }]
      : [])
  ]
}

/**
 * Map types we may change or replace on short notice, outside the regular
 * deprecation path. Wherever a user picks or sees such a type, it says so.
 * The default map type in the global settings marks the same types.
 */
const EXPERIMENTAL_MAP_TYPES: ReadonlySet<MapViewType> = new Set(['flow', 'foldertree'])

export function isExperimentalMapType(type: MapViewType): boolean {
  return EXPERIMENTAL_MAP_TYPES.has(type)
}

/** ``title`` as the name of the map type ``type``, marked if that type is experimental. */
export function mapTypeTitle(
  type: MapViewType,
  title: TranslatedString,
  _t: TranslateFn
): TranslatedString {
  return isExperimentalMapType(type) ? _t('%{type} (experimental)', { type: title }) : title
}

export function mapTypeOptions(_t: TranslateFn) {
  const options: { name: MapViewType; title: TranslatedString }[] = [
    { name: 'static', title: _t('Static map') },
    { name: 'geo', title: _t('Geo map') },
    { name: 'flow', title: _t('Flow map') },
    { name: 'radar', title: _t('Radar map') },
    { name: 'foldertree', title: _t('Folder tree') },
    { name: 'presentation', title: _t('Presentation') }
  ]
  return options.map((o) => ({ ...o, title: mapTypeTitle(o.name, o.title, _t) }))
}

export function lineStyleOptions(
  _t: TranslateFn
): { name: string | null; title: TranslatedString }[] {
  const source = LINE_STYLES
  const titles = lineStyleTitles(_t)
  return [
    { name: null, title: _t('Default') },
    ...source.map((s) => {
      const title = titles[s.name]
      return { name: s.name, title: title ?? untranslated(s.title) }
    })
  ]
}

/** What a dynamic group collects: hosts or their services. */
export function dyngroupTypeOptions(_t: TranslateFn) {
  return [
    { name: 'host', title: _t('Hosts') },
    { name: 'service', title: _t('Services') }
  ]
}

/** What a line can show the state of. */
export function lineObjectTypeOptions(_t: TranslateFn) {
  const types: MonitoredObjectType[] = [
    'host',
    'service',
    'hostgroup',
    'servicegroup',
    'dyngroup',
    'map',
    'aggregation'
  ]
  return types.map((type) => ({ name: type, title: objectTypeLabel(type, _t) }))
}

export function linePerfdataLabelOptions(_t: TranslateFn) {
  return [
    { name: 'none', title: _t('None') },
    { name: 'percent', title: _t('Percent') },
    { name: 'bandwidth', title: _t('Bandwidth') },
    { name: 'both', title: _t('Both') }
  ]
}
