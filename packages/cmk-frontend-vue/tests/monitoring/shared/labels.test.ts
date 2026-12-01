/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { labelItemText } from '@/monitoring/shared/components/cell/labelCellItem'
import {
  labelColor,
  labelCondition,
  tagCondition,
  toLabelItems,
  toNameItems,
  toTagItems
} from '@/monitoring/shared/labels'

describe('labelColor', () => {
  it('gives a label the colour of the source it was set from', () => {
    expect(labelColor('discovered')).toBe('discovered')
    expect(labelColor('explicit')).toBe('explicit')
    expect(labelColor('ruleset')).toBe('ruleset')
  })

  /** The classic view has no fourth source colour: what is left over is the cyan of a plain tag. */
  it('gives a label whose source says nothing the plain label colour', () => {
    expect(labelColor('unspecified')).toBe('label')
    expect(labelColor('')).toBe('label')
  })
})

describe('toLabelItems', () => {
  it('reads the colour of each label off its source', () => {
    const items = toLabelItems({
      'cmk/check_plugin': { value: 'cpu_load', source: 'discovered' },
      owner: { value: 'platform', source: 'explicit' },
      'cmk/site': { value: 'heute', source: 'ruleset' }
    })

    expect(items.map((item) => [labelItemText(item), item.color])).toEqual([
      ['cmk/check_plugin: cpu_load', 'discovered'],
      ['cmk/site: heute', 'ruleset'],
      ['owner: platform', 'explicit']
    ])
  })

  it('keeps the key and the value of each label apart, for the value to stand out', () => {
    const [item] = toLabelItems({ 'cmk/os_family': { value: 'linux', source: 'discovered' } })

    expect(item && 'keyValue' in item ? item.keyValue : undefined).toEqual({
      key: 'cmk/os_family',
      value: 'linux'
    })
  })
})

describe('toTagItems', () => {
  it('leaves every tag in the plain grey a contact group carries', () => {
    expect(toTagItems({ criticality: 'prod', networking: 'lan' })).toEqual([
      { text: 'criticality: prod', tag: { group: 'criticality', value: 'prod' } },
      { text: 'networking: lan', tag: { group: 'networking', value: 'lan' } }
    ])
  })
})

describe('tagCondition', () => {
  it('filters by the group and value of the tag, not by how the entry reads', () => {
    const [item] = toTagItems({ site: 'eu: west' })

    expect(tagCondition(item!)).toStrictEqual({
      type: 'condition',
      field: 'tags',
      op: 'all_of',
      value: ['site:eu: west']
    })
  })

  it('refuses an entry that is not a tag, rather than filtering for nothing', () => {
    const [item] = toNameItems(['criticality: prod'])

    expect(() => tagCondition(item!)).toThrow()
  })
})

describe('labelCondition', () => {
  const valueOf = (value: string) => labelCondition({ keyValue: { key: 'env', value } }).value

  it('asks for the clicked label as is', () => {
    expect(valueOf('prod')).toEqual(['env:prod'])
  })

  /** A trailing `*` would match by prefix: `env:prod*` takes `prod` and `production`, too. */
  it('asks for a value ending in * as a literal one', () => {
    expect(valueOf('prod*')).toEqual(['env:prod\\*'])
  })

  it('asks for a value of just * as a literal one, not for any value', () => {
    expect(valueOf('*')).toEqual(['env:\\*'])
  })

  it('asks for an empty value as an empty value', () => {
    expect(valueOf('')).toEqual(['env:'])
  })
})
