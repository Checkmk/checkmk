/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { MapElement, ObjectState } from '@/maps/types/api'

import { getEffectiveObjectType } from './naming'
import { STATEFUL_OBJECT_TYPES, isProblemState } from './problemState'

/**
 * Quicksearch tokens — mirror Checkmk's monitoring quicksearch prefixes so
 * operators can be selective without learning new syntax.
 *
 *   h:srv     host_name contains "srv"
 *   s:cpu     service_description contains "cpu"
 *   hg:linux  a host group whose name contains "linux", or a host in one and its services
 *   sg:db     a service group whose name contains "db", or a service in one
 *   id:foo    object id contains "foo"
 *   hl:os:linux   host label os:linux
 *   sl:k:v        service label k:v
 *   tg:criticality:prod   host tag, or tg:prod by its ID
 *
 * Labels, tags and group members are matched by Livestatus (see
 * useSearchMatches); labels and tags as the Checkmk search does, so their
 * values keep their case.
 *
 * Bare tokens (no prefix) match any of the searchable fields. Multiple
 * space-separated tokens are AND-combined.
 */

export type FilterField =
  | 'host'
  | 'service'
  | 'hostgroup'
  | 'servicegroup'
  | 'hostlabel'
  | 'servicelabel'
  | 'hosttag'
  | 'id'
  | 'any'

const PREFIX_MAP: Record<string, FilterField> = {
  h: 'host',
  s: 'service',
  hg: 'hostgroup',
  sg: 'servicegroup',
  hl: 'hostlabel',
  sl: 'servicelabel',
  tg: 'hosttag',
  id: 'id'
}

/** Matched exactly by Livestatus, as the Checkmk search does. */
const CASED_FIELDS: ReadonlySet<FilterField> = new Set(['hostlabel', 'servicelabel', 'hosttag'])

export interface FilterTerm {
  field: FilterField
  needle: string
  /** For a needle with ``*`` in it, which stands for any run of characters: the parts between. */
  parts?: string[]
}

function termOf(field: FilterField, needle: string): FilterTerm {
  return needle.includes('*')
    ? { field, needle, parts: needle.split('*').filter(Boolean) }
    : { field, needle }
}

/** Whether ``parts`` occur in ``value`` in this order, in linear time whatever the stars. */
function holdsInOrder(value: string, parts: readonly string[]): boolean {
  let from = 0
  for (const part of parts) {
    const at = value.indexOf(part, from)
    if (at < 0) {
      return false
    }
    from = at + part.length
  }
  return true
}

const PREFIX_KEYS = Object.keys(PREFIX_MAP).join('|')
const PREFIX_WS_RE = new RegExp(`(^|\\s)(${PREFIX_KEYS}):\\s+(?=\\S)`, 'g')

export function parseFilterTerms(query: string): FilterTerm[] {
  const terms: FilterTerm[] = []
  // Prefixes are case-sensitive (lowercase only), matching Checkmk where
  // "S:"/"H:" are not operators — so the query is not lowercased before the
  // prefix check; only each needle is, for case-insensitive value matching.
  const normalized = query.trim().replace(PREFIX_WS_RE, '$1$2:')
  for (const raw of normalized.split(/\s+/)) {
    if (!raw) {
      continue
    }
    const colon = raw.indexOf(':')
    if (colon > 0) {
      const prefix = raw.slice(0, colon)
      const value = raw.slice(colon + 1)
      const field = PREFIX_MAP[prefix]
      if (field && value) {
        terms.push(termOf(field, CASED_FIELDS.has(field) ? value : value.toLowerCase()))
        continue
      }
    }
    terms.push(termOf('any', raw.toLowerCase()))
  }
  return terms
}

/**
 * Generic matcher: the caller supplies a resolver mapping a FilterField to the
 * string values that should be searched on the underlying entity. Sharing this
 * keeps Static/Geo/Flow/Radar quicksearch behavior in sync.
 */
export function matchesFilterTerms(
  terms: FilterTerm[],
  getValues: (field: FilterField) => string[],
  /** Whether Livestatus matched the entity, e.g. as a member of the group a term names. */
  livestatus: (term: FilterTerm) => boolean = () => false
): boolean {
  if (terms.length === 0) {
    return true
  }
  return terms.every(
    (term) => getValues(term.field).some((value) => termMatches(term, value)) || livestatus(term)
  )
}

/** Whether ``value`` holds what ``term`` asks for, regardless of case. */
export function termMatches(term: FilterTerm, value: string): boolean {
  const lower = value.toLowerCase()
  return term.parts ? holdsInOrder(lower, term.parts) : lower.includes(term.needle)
}

function mapElementFieldValue(obj: MapElement, field: FilterField): string[] {
  switch (field) {
    case 'host':
      return [obj.host_name ?? '']
    case 'service':
      return [obj.service_description ?? '']
    case 'hostgroup':
      return getEffectiveObjectType(obj) === 'hostgroup' ? [obj.group_name ?? ''] : []
    case 'servicegroup':
      return getEffectiveObjectType(obj) === 'servicegroup' ? [obj.group_name ?? ''] : []
    case 'hostlabel':
    case 'servicelabel':
    case 'hosttag':
      return []
    case 'id':
      return [obj.id]
    case 'any':
      return [
        obj.id,
        obj.host_name ?? '',
        obj.service_description ?? '',
        obj.group_name ?? '',
        obj.aggregation_id ?? '',
        obj.map_name ?? '',
        obj.label?.text ?? ''
      ]
  }
}

export function objectMatchesFilter(obj: MapElement, query: string): boolean {
  return objectMatchesTerms(obj, parseFilterTerms(query), () => false)
}

/**
 * Matching against already-parsed terms, for a renderer that tests many objects
 * against one query — parsing it per object is the same work over and over.
 */
export function objectMatchesTerms(
  obj: MapElement,
  terms: FilterTerm[],
  /** What Livestatus matched for the terms the map cannot answer itself. */
  livestatus: LivestatusMatcher
): boolean {
  return matchesFilterTerms(
    terms,
    (field) => mapElementFieldValue(obj, field),
    (term) =>
      livestatus(
        term,
        obj.host_name,
        getEffectiveObjectType(obj) === 'service' ? obj.service_description : null
      )
  )
}

export type LivestatusMatcher = (
  term: FilterTerm,
  host: string | null | undefined,
  service: string | null | undefined
) => boolean

/** The hosts a map's objects name, the ones a Livestatus search asks about. */
export function hostNamesOf(objects: readonly MapElement[]): string[] {
  return [...new Set(objects.flatMap((object) => (object.host_name ? [object.host_name] : [])))]
}

// Non-matches are desaturated too, not just faded, so matches read by colour on
// a busy map; renderers also raise matches above dimmed neighbours.
export const DIMMED_OPACITY = 0.15
export const DIMMED_FILTER = 'grayscale(1)'

/** How every renderer draws an object the map's filter left out. */
export function dimmedStyle(dimmed: boolean): { opacity?: string; filter?: string } {
  return dimmed ? { opacity: String(DIMMED_OPACITY), filter: DIMMED_FILTER } : {}
}

// "Problems only" map toggle: stateful objects must currently be in a
// problem state to stay; decorative types (image, textbox, …) and an inactive
// toggle always pass. A line bound to a state of its own goes by that state,
// any other line goes with the objects it connects, so none ends in empty
// space. Shared by the static and geo map canvases.
export function problemObjects(
  objects: MapElement[],
  problemsOnly: boolean | undefined,
  states: Readonly<Record<string, ObjectState | undefined>>
): MapElement[] {
  if (!problemsOnly) {
    return objects
  }
  const passes = (object: MapElement, type: string): boolean =>
    !STATEFUL_OBJECT_TYPES.has(type) || isProblemState(states[object.id]?.state)
  const ids = new Set(objects.map((object) => object.id))
  const shown = new Set(
    objects
      .filter((object) => object.type !== 'line' && passes(object, object.type))
      .map((object) => object.id)
  )
  const reaches = (ref: string | null | undefined): boolean =>
    !ref || !ids.has(ref) || shown.has(ref)
  return objects.filter((object) => {
    if (object.type !== 'line') {
      return shown.has(object.id)
    }
    const bound = getEffectiveObjectType(object)
    return STATEFUL_OBJECT_TYPES.has(bound)
      ? passes(object, bound)
      : reaches(object.start_ref) && reaches(object.end_ref)
  })
}
