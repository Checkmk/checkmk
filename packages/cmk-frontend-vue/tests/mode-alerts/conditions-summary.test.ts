/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type {
  ConditionChoices,
  Dictionary,
  SingleChoice
} from 'cmk-shared-typing/typescript/vue_formspec_components'
import { expect, test } from 'vitest'

import { conditionsSummary } from '@/mode-alerts/conditions-summary'
import type { HostConditions } from '@/mode-alerts/types'

import { CONDITIONS_SPEC, FOLDER_PATHS, LINUX_FOLDER, MAIN_FOLDER } from './conditions-spec'

const hostTags: ConditionChoices = {
  type: 'condition_choices',
  title: 'Host tags',
  help: '',
  validators: [],
  condition_groups: {
    criticality: {
      title: 'Criticality',
      conditions: [
        { name: 'prod', title: 'Productive system' },
        { name: 'test', title: 'Test system' }
      ]
    }
  },
  i18n: {
    choose_operator: '',
    choose_condition: '',
    add_condition_label: '',
    select_condition_group_to_add: '',
    no_more_condition_groups_to_add: '',
    eq_operator: '',
    ne_operator: '',
    or_operator: '',
    nor_operator: ''
  }
}

// Titled like the Setup page does it, indenting subfolders as a tree
function treeFolders(choice: SingleChoice): SingleChoice {
  return {
    ...choice,
    elements: [
      { name: MAIN_FOLDER, title: 'Main' },
      { name: LINUX_FOLDER, title: `${'\u00a0'.repeat(6)}\u2514\u2500 Linux` }
    ]
  }
}

const SPEC: Dictionary = {
  ...CONDITIONS_SPEC,
  elements: [
    ...CONDITIONS_SPEC.elements.map((element) =>
      element.name === 'folder_path'
        ? { ...element, parameter_form: treeFolders(element.parameter_form as SingleChoice) }
        : element
    ),
    {
      name: 'host_tags',
      required: false,
      group: null,
      default_value: [],
      render_only: false,
      parameter_form: hostTags
    }
  ]
}

function summary(conditions: Partial<HostConditions>): Record<string, string> {
  const lines = conditionsSummary({ folder_path: MAIN_FOLDER, ...conditions }, SPEC, FOLDER_PATHS)
  return Object.fromEntries(lines.map(({ label, value }) => [label, value]))
}

function labels(count: number): NonNullable<HostConditions['host_label_groups']> {
  return [
    {
      operator: 'and',
      label_group: Array.from({ length: count }, (_, index) => ({
        operator: 'and' as const,
        label: `app:${index}`
      }))
    }
  ]
}

test('without further conditions only the folder is summed up', () => {
  expect(summary({})).toEqual({ Folder: 'Main' })
})

test('the folder is named by its own name only, not its place in the tree', () => {
  expect(summary({ folder_path: LINUX_FOLDER }).Folder).toBe('Linux')
})

test('tag conditions are named by the titles of their groups and tags', () => {
  expect(
    summary({
      host_tags: [
        { group_name: 'criticality', value: { oper_eq: 'prod' } },
        { group_name: 'criticality', value: { oper_nor: ['prod', 'test'] } }
      ]
    })['Host tags']
  ).toBe('Criticality is Productive system, Criticality is none of Productive system, Test system')
})

test('more than two tag conditions are only counted', () => {
  const tag = { group_name: 'criticality', value: { oper_ne: 'test' } }

  expect(summary({ host_tags: [tag, tag, tag] })['Host tags']).toBe('3 conditions')
})

test('labels are listed with how they are combined', () => {
  expect(
    summary({
      host_label_groups: [
        { operator: 'and', label_group: [{ operator: 'and', label: 'os:linux' }] },
        { operator: 'not', label_group: [{ operator: 'and', label: 'env:test' }] }
      ]
    })['Host labels']
  ).toBe('os:linux and not env:test')
})

test('more than two labels are only counted', () => {
  expect(summary({ host_label_groups: labels(3) })['Host labels']).toBe('3 labels')
})

test('label groups without labels are left out', () => {
  expect(summary({ host_label_groups: labels(0) })).not.toHaveProperty('Host labels')
})

test('explicit hosts are listed', () => {
  expect(
    summary({ explicit_hosts: { value: ['web01', 'web02'], negate: false } })['Explicit hosts']
  ).toBe('web01, web02')
})

test('more than two explicit hosts are only counted', () => {
  expect(
    summary({ explicit_hosts: { value: ['web01', 'web02', 'web03'], negate: false } })[
      'Explicit hosts'
    ]
  ).toBe('3 hosts')
})

test('negated explicit hosts select all other hosts', () => {
  expect(summary({ explicit_hosts: { value: ['web01'], negate: true } })['Explicit hosts']).toBe(
    'All except web01'
  )
})
