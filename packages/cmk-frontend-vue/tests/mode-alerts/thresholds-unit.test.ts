/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { FormSpec } from 'cmk-shared-typing/typescript/vue_formspec_components'
import { expect, test } from 'vitest'

import { withUnit } from '@/mode-alerts/thresholds-unit'

function float(unit: string): Record<string, unknown> {
  return { type: 'float', title: 'Warning at', unit }
}

function tuple(...elements: Record<string, unknown>[]): FormSpec {
  return { type: 'tuple', title: '', elements } as unknown as FormSpec
}

test('a plain number field gets the unit', () => {
  expect(withUnit(tuple(float('')), 'ms')).toEqual(tuple(float('ms')))
})

test('a number field with a unit of its own keeps it', () => {
  expect(withUnit(tuple(float('%')), 'ms')).toEqual(tuple(float('%')))
})

test.each([null, ''])('without a unit the spec is left as is (%s)', (unit) => {
  const spec = tuple(float(''))
  expect(withUnit(spec, unit)).toBe(spec)
})
