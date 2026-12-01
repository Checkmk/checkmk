/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { labelShown, labelTemplate, mapLabels } from '@/maps/map/composables/useMapLabels'

import { anObject } from '../../support/fixtures'

const GLOBAL = { label_visibility: 'never', label_template: '{{alias}}' } as const

describe('mapLabels', () => {
  it('takes the map over the global setting', () => {
    expect(mapLabels({ label_visibility: 'always', label_template: '{{name}}' }, GLOBAL)).toEqual({
      visibility: 'always',
      template: '{{name}}'
    })
  })

  it('inherits the global setting where the map sets none', () => {
    expect(mapLabels({ label_visibility: null, label_template: null }, GLOBAL)).toEqual({
      visibility: 'never',
      template: '{{alias}}'
    })
  })
})

describe('labelShown', () => {
  const label = { show: false, x: 0, y: 0, size: 11, color: '#fff', background: 'transparent' }
  const hidden = anObject({ id: 'o', type: 'host', label })
  const image = anObject({ id: 'i', type: 'image', label })

  it('leaves it to the object without a visibility', () => {
    expect(labelShown(hidden, { visibility: null, template: null })).toBe(false)
  })

  it('shows the label of every object where the visibility says so', () => {
    expect(labelShown(hidden, { visibility: 'always', template: null })).toBe(true)
  })

  it('leaves a decoration to itself', () => {
    expect(labelShown(image, { visibility: 'always', template: null })).toBe(false)
  })
})

describe('labelTemplate', () => {
  const labels = { visibility: null, template: '{{name}}' }

  it('captions an object with a state', () => {
    expect(labelTemplate(anObject({ id: 'o', type: 'host' }), labels)).toBe('{{name}}')
  })

  it('does not caption a decoration', () => {
    expect(labelTemplate(anObject({ id: 'l', type: 'line' }), labels)).toBeNull()
  })
})
