/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, jest, test } from '@jest/globals'

import { toggle_group_rows } from '@/modules/selection'

// The selection is persisted via AJAX, which jsdom can't serve
jest.mock('@/modules/ajax', () => ({ call_ajax: jest.fn() }))

function checked_services(): string[] {
  return Array.from(
    document.querySelectorAll<HTMLInputElement>('tr.data input[type=checkbox]:checked')
  ).map((checkbox) => checkbox.name)
}

describe('toggle_group_rows', () => {
  // The group headers of the groups scrolled past carry a further class, see layout.ts. The
  // selection persists across the tests, so each of them needs its own checkbox names.
  function render_groups(group_header_classes: string[], prefix: string) {
    document.body.innerHTML = `<table class="data table">${group_header_classes
      .map(
        (classes, group) => `
      <tr class="${classes}"><td class="groupheader"></td></tr>
      <tr class="column_headers"><th><input type="checkbox" name="${prefix}_group_${group}"></th></tr>
      <tr class="data"><td><input type="checkbox" name="${prefix}_cpu_of_group_${group}"></td></tr>
      <tr class="data"><td><input type="checkbox" name="${prefix}_memory_of_group_${group}"></td></tr>`
      )
      .join('')}</table>`
  }

  function toggle_group(group: number, prefix: string) {
    toggle_group_rows(
      document.querySelector<HTMLInputElement>(`input[name="${prefix}_group_${group}"]`)!
    )
  }

  test('finds the start of a group whose own header is scrolled past', () => {
    render_groups(['groupheader scrolled_past', 'groupheader scrolled_past', 'groupheader'], 'a')

    toggle_group(1, 'a')

    expect(checked_services()).toEqual(['a_cpu_of_group_1', 'a_memory_of_group_1'])
  })

  test('finds the end of a group followed by a header that is scrolled past', () => {
    render_groups(['groupheader', 'groupheader scrolled_past'], 'b')

    toggle_group(0, 'b')

    expect(checked_services()).toEqual(['b_cpu_of_group_0', 'b_memory_of_group_0'])
  })
})
