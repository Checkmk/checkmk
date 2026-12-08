/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, test } from '@jest/globals'

import { sync_box_column_header_offsets, sync_column_header_offsets } from '@/modules/layout'

// jsdom has no ResizeObserver
const original_resize_observer = globalThis.ResizeObserver
let trigger_resize: () => void

beforeEach(() => {
  // Like the real one, the stub reports the initial sizes once, and tests can report later size
  // changes via trigger_resize.
  globalThis.ResizeObserver = class {
    has_reported = false
    constructor(callback: () => void) {
      trigger_resize = callback
    }
    observe() {
      if (!this.has_reported) {
        this.has_reported = true
        trigger_resize()
      }
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
})

afterEach(() => {
  globalThis.ResizeObserver = original_resize_observer
})

function set_height(element: HTMLElement, height: number) {
  element.getBoundingClientRect = () => ({ height }) as DOMRect
}

function sticky_offset(element: HTMLElement): string {
  return element.style.getPropertyValue('--column-header-top')
}

describe('sync_box_column_header_offsets', () => {
  let box_layout: HTMLElement
  let group_headers: NodeListOf<HTMLElement>
  let column_header_tables: NodeListOf<HTMLElement>

  // The first group header sticks at the top, the second one at a negative top, as in the layout
  // "Balanced graph boxes", where the padding of the page content is scrolled out of sight.
  beforeEach(() => {
    document.body.innerHTML = `<table class="boxlayout"><tr><td class="boxcolumn">
      <div class="boxgroup">
        <table class="groupheader" style="top: 0px"></table><table class="data"></table>
      </div>
      <div class="boxgroup">
        <table class="groupheader" style="top: -16px"></table><table class="data"></table>
      </div>
    </td></tr></table>`
    box_layout = document.querySelector<HTMLElement>('table.boxlayout')!
    group_headers = document.querySelectorAll<HTMLElement>('table.groupheader')
    column_header_tables = document.querySelectorAll<HTMLElement>('table.data')
  })

  test('the column headers of each group stick below the visible part of its group header', () => {
    set_height(group_headers[0], 48)
    set_height(group_headers[1], 72)

    sync_box_column_header_offsets(box_layout)

    expect([...column_header_tables].map(sticky_offset)).toEqual(['48px', '56px'])
  })

  test('the offsets follow later height changes of the group headers', () => {
    set_height(group_headers[0], 24)
    set_height(group_headers[1], 40)
    sync_box_column_header_offsets(box_layout)

    set_height(group_headers[1], 72)
    trigger_resize()

    expect([...column_header_tables].map(sticky_offset)).toEqual(['24px', '56px'])
  })

  // Reading a height after a write forces a layout per group, so views with many groups would
  // get slow on load and resize.
  test('all heights are read before any offset is written', () => {
    const accesses: string[] = []
    group_headers.forEach((group_header) => {
      group_header.getBoundingClientRect = () => {
        accesses.push('read')
        return { height: 48 } as DOMRect
      }
    })
    column_header_tables.forEach((table) => {
      table.style.setProperty = () => {
        accesses.push('write')
      }
    })

    sync_box_column_header_offsets(box_layout)

    expect(accesses).toEqual(['read', 'read', 'write', 'write'])
  })

  test('a box layout without group headers is left alone', () => {
    document.body.innerHTML =
      '<table class="boxlayout"><tr><td class="boxcolumn"></td></tr></table>'

    expect(() =>
      sync_box_column_header_offsets(document.querySelector<HTMLElement>('table.boxlayout')!)
    ).not.toThrow()
  })
})

describe('sync_column_header_offsets', () => {
  let table: HTMLElement
  let group_header_cells: NodeListOf<HTMLElement>
  let column_header_rows: NodeListOf<HTMLElement>

  // The first group header sticks at the top, the later ones at a negative top, as their
  // headline has a margin above it that is scrolled out of sight.
  beforeEach(() => {
    document.body.innerHTML = `<table class="data table">
      <tr class="groupheader"><td class="groupheader" style="top: 0px"></td></tr>
      <tr class="column_headers"><th>Service</th></tr>
      <tr class="data"><td>CPU load</td></tr>
      <tr class="groupheader"><td class="groupheader" style="top: -16px"></td></tr>
      <tr class="column_headers"><th>Service</th></tr>
      <tr class="data"><td>Memory</td></tr>
    </table>`
    table = document.querySelector<HTMLElement>('table')!
    group_header_cells = document.querySelectorAll<HTMLElement>('td.groupheader')
    column_header_rows = document.querySelectorAll<HTMLElement>('tr.column_headers')
  })

  test('the column headers of each group stick below the visible part of its group header', () => {
    set_height(group_header_cells[0], 48)
    set_height(group_header_cells[1], 64)

    sync_column_header_offsets(table)

    expect([...column_header_rows].map(sticky_offset)).toEqual(['48px', '48px'])
  })

  test('the offsets follow later height changes of the group headers', () => {
    set_height(group_header_cells[0], 24)
    set_height(group_header_cells[1], 40)
    sync_column_header_offsets(table)

    set_height(group_header_cells[1], 72)
    trigger_resize()

    expect([...column_header_rows].map(sticky_offset)).toEqual(['24px', '56px'])
  })

  test('a group without column headers gets no offset', () => {
    document.body.innerHTML = `<table class="data table">
      <tr class="groupheader"><td class="groupheader" style="top: 0px"></td></tr>
      <tr class="data"><td><table class="data"><tr><th>Legend</th></tr></table></td></tr>
    </table>`
    const table_without_column_headers = document.querySelector<HTMLElement>('table')!
    const first_group_header_cell = document.querySelector<HTMLElement>('td.groupheader')!
    const data_row = document.querySelector<HTMLElement>('tr.data')!
    set_height(first_group_header_cell, 48)

    sync_column_header_offsets(table_without_column_headers)

    expect(sticky_offset(data_row)).toBe('')
  })
})
