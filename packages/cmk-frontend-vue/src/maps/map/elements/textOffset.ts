/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { MapElement } from '@/maps/types/api'

/**
 * Moves a text-only object's box by its label offset. The text is the object
 * there, so the box that takes the pointer and draws the selection and focus
 * goes along. ``translate`` rather than ``transform``, which the box already
 * uses to center itself on its position.
 */
export function textOffsetStyle(object: MapElement): { translate?: string } {
  if (object.display?.mode !== 'text') {
    return {}
  }
  const x = object.label?.x ?? 0
  const y = object.label?.y ?? 0
  return x || y ? { translate: `${x}px ${y}px` } : {}
}
