/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
// Shared derivations for a map's visuals ownership + sharing state, used by
// the overview table, the cards and the own/other/built-in grouping. Returns
// semantic kinds (not translated strings) so each component owns its i18n.
import type { MapRead } from '@/maps/types/api'

export type MapVisibility = 'private' | 'published' | 'shared_groups' | 'shared_sites'
export type MapOwnerKind = 'builtin' | 'you' | 'other'

export function mapVisibility(map: MapRead): MapVisibility {
  const p = map.public
  if (p === true) {
    return 'published'
  }
  if (Array.isArray(p)) {
    return p[0] === 'sites' ? 'shared_sites' : 'shared_groups'
  }
  return 'private'
}

export function mapOwnerKind(
  map: Pick<MapRead, 'owner' | 'is_builtin'>,
  currentUserId: string | undefined
): MapOwnerKind {
  if (map.is_builtin) {
    return 'builtin'
  }
  if (map.owner && map.owner === currentUserId) {
    return 'you'
  }
  return 'other'
}

/** The owner kinds in the order the map list shows them. */
export const OWNER_ORDER: readonly MapOwnerKind[] = ['you', 'other', 'builtin']

/**
 * The order a drag stored. The list arrives sorted by title, and the sort is
 * stable, so maps that were never dragged keep that order.
 */
export function byStoredOrder(a: MapRead, b: MapRead): number {
  return a.sort_order - b.sort_order
}

/**
 * Owner by owner, by user ID, each owner's maps in the order they dragged
 * them into: a sort order only means something among the maps of one owner,
 * and a pool rotates as each owner arranged their maps.
 */
function byOwnerAndStoredOrder(a: MapRead, b: MapRead): number {
  const ownerA = a.owner ?? ''
  const ownerB = b.owner ?? ''
  if (ownerA !== ownerB) {
    return ownerA < ownerB ? -1 : 1
  }
  return byStoredOrder(a, b)
}

/**
 * The maps in the order the map list shows them: yours, then others', then the
 * built-in ones, each with its owner kind. A rotation goes in this order too,
 * so what a wall shows next is what follows in its list.
 */
export function inListOrder(
  maps: readonly MapRead[],
  currentUserId: string | undefined
): { map: MapRead; kind: MapOwnerKind }[] {
  const buckets = new Map<MapOwnerKind, { map: MapRead; kind: MapOwnerKind }[]>(
    OWNER_ORDER.map((kind) => [kind, []])
  )
  for (const map of maps) {
    const kind = mapOwnerKind(map, currentUserId)
    buckets.get(kind)?.push({ map, kind })
  }
  return OWNER_ORDER.flatMap((kind) =>
    (buckets.get(kind) ?? []).sort((a, b) => byOwnerAndStoredOrder(a.map, b.map))
  )
}
