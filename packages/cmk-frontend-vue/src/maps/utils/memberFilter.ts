/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { MapElement, ObjectType } from '@/maps/types/api'

/** Where the daemon leaves out members as NagVis does; a grid's apply to its hosts. */
export function leavesOutMembers(
  type: ObjectType,
  objectTypes: MapElement['object_types'] | undefined
): boolean {
  return (
    type === 'host' ||
    type === 'hostgroup' ||
    type === 'servicegroup' ||
    (type === 'grid' && objectTypes !== 'service')
  )
}

/**
 * The pattern whose members the object's state and counts leave out, as the
 * daemon's ``_state_exclusion`` picks it: the one for the state wins.
 */
export function stateExclusion(object: MapElement): string | null {
  if (!leavesOutMembers(object.type, object.object_types)) {
    return null
  }
  return object.exclude_member_states || object.exclude_members || null
}
