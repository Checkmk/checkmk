/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { FormSpec } from 'cmk-shared-typing/typescript/vue_formspec_components'

function withFloatUnit(node: unknown, unit: string): unknown {
  if (Array.isArray(node)) {
    return node.map((element) => withFloatUnit(element, unit))
  }
  if (node === null || typeof node !== 'object') {
    return node
  }
  const copy = Object.fromEntries(
    Object.entries(node).map(([key, value]) => [key, withFloatUnit(value, unit)])
  )
  // Fields with a unit of their own, such as percentages or standard deviations, keep it
  return copy['type'] === 'float' && !copy['unit'] ? { ...copy, unit } : copy
}

/** The levels spec with the unit of the selected services next to its plain number fields. */
export function withUnit(spec: FormSpec, unit: string | null): FormSpec {
  return unit === null || unit === '' ? spec : (withFloatUnit(spec, unit) as FormSpec)
}
