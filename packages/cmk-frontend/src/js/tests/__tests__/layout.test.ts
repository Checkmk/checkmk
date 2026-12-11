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
let resize_observers: { is_disconnected: boolean }[]

beforeEach(() => {
  resize_observers = []
  // Like the real one, the stub reports the initial sizes once, and tests can report later size
  // changes via trigger_resize. The stubs created are kept in resize_observers.
  globalThis.ResizeObserver = class {
    has_reported = false
    is_disconnected = false
    constructor(callback: () => void) {
      trigger_resize = callback
      resize_observers.push(this)
    }
    observe() {
      if (!this.has_reported) {
        this.has_reported = true
        trigger_resize()
      }
    }
    unobserve() {}
    disconnect() {
      this.is_disconnected = true
    }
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

  test('the observer of a box layout replaced by a view reload is disconnected', () => {
    sync_box_column_header_offsets(box_layout)
    document.body.innerHTML = box_layout.outerHTML

    sync_box_column_header_offsets(document.querySelector<HTMLElement>('table.boxlayout')!)

    expect(resize_observers.map(({ is_disconnected }) => is_disconnected)).toEqual([true, false])
  })

  test('the observer of a box layout that is still shown is kept', () => {
    sync_box_column_header_offsets(box_layout)
    sync_box_column_header_offsets(box_layout)

    expect(resize_observers.map(({ is_disconnected }) => is_disconnected)).toEqual([false, false])
  })

  test('the observer of a replaced box layout is disconnected without new groups', () => {
    sync_box_column_header_offsets(box_layout)
    document.body.innerHTML =
      '<table class="boxlayout"><tr><td class="boxcolumn"></td></tr></table>'

    sync_box_column_header_offsets(document.querySelector<HTMLElement>('table.boxlayout')!)

    expect(resize_observers.map(({ is_disconnected }) => is_disconnected)).toEqual([true])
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

  test('the observer of a table replaced by a view reload is disconnected', () => {
    sync_column_header_offsets(table)
    document.body.innerHTML = table.outerHTML

    sync_column_header_offsets(document.querySelector<HTMLElement>('table')!)

    expect(resize_observers.map(({ is_disconnected }) => is_disconnected)).toEqual([true, false])
  })
})

describe('sync_column_header_offsets for groups scrolled past', () => {
  const row_height = 20
  const container_top = 100
  let scrolled: number
  let scroll_events: EventTarget
  let group_rows: HTMLElement[][]

  // Three groups of a group header row, optionally a row of column headers, and a data row each.
  // The rows are laid out below each other, scrolled up by `scrolled`. A table in a container
  // starts at the top of the container, the one of the page at the top of the page.
  function render_table({
    with_column_headers = true,
    in_container = false,
    folded_rows = false
  } = {}) {
    const table_html = `<table class="data table">${[1, 2, 3]
      .map(
        (group) => `
      <tr class="groupheader"><td class="groupheader"></td></tr>
      ${with_column_headers ? '<tr class="column_headers"><th>Service</th></tr>' : ''}
      <tr class="data"><td>Service of group ${group}</td></tr>`
      )
      .join('')}</table>`
    document.body.innerHTML = in_container
      ? `<div style="overflow-y: auto">${table_html}</div>`
      : table_html

    const table = document.querySelector<HTMLElement>('table')!
    const top = in_container ? container_top : 0
    const rows = Array.from(table.querySelectorAll<HTMLElement>('tr'))
    rows.forEach((row, index) => {
      row.getBoundingClientRect = () =>
        folded_rows && row.classList.contains('data')
          ? ({ top: 0, bottom: 0 } as DOMRect)
          : ({
              top: top + index * row_height - scrolled,
              bottom: top + (index + 1) * row_height - scrolled
            } as DOMRect)
    })
    table.getBoundingClientRect = () =>
      ({
        top: top - scrolled,
        bottom: top + rows.length * row_height - scrolled
      }) as DOMRect
    const container = table.parentElement!
    if (in_container) {
      container.getBoundingClientRect = () => ({ top: container_top }) as DOMRect
      scroll_events = container
    } else {
      scroll_events = window
    }

    const rows_per_group = with_column_headers ? 3 : 2
    group_rows = [0, 1, 2].map((group) =>
      rows.slice(group * rows_per_group, (group + 1) * rows_per_group)
    )
    sync_column_header_offsets(table)
    return table
  }

  function scroll_to(position: number) {
    scrolled = position
    scroll_events.dispatchEvent(new Event('scroll'))
  }

  // Whether the group header and the column headers of each group are released
  function sticky_rows_released(): [boolean, boolean][] {
    return group_rows.map(([header_row, column_header_row]) => [
      header_row.classList.contains('scrolled_past'),
      column_header_row.classList.contains('scrolled_past')
    ])
  }

  beforeEach(() => {
    scrolled = 0
  })

  test('the group header and the column headers of the groups before the visible one are released', () => {
    render_table()

    // The group header of the third group is the topmost row in view
    scroll_to(130)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('a scroll that lands in the middle of a group releases the groups before it', () => {
    render_table()

    // No group header is in view: the scroll skipped them all
    scroll_to(150)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('the groups stay as they are while the next group header slides up over them', () => {
    render_table()

    // The last row of the first group is the topmost in view, the next group header is below it
    scroll_to(50)

    expect(sticky_rows_released()).toEqual([
      [false, false],
      [false, false],
      [false, false]
    ])
  })

  test('the topmost group in view is the current one, when the next group header reaches the edge', () => {
    render_table()

    // The group header of the second group is partly above the top edge, so it is the topmost row
    scroll_to(70)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [false, false],
      [false, false]
    ])
  })

  test('the sticky cells show up again when scrolling back up', () => {
    render_table()
    scroll_to(130)

    scroll_to(70)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [false, false],
      [false, false]
    ])
  })

  test('the state stays as it is while the table is scrolled out of sight', () => {
    render_table()
    scroll_to(130)

    scroll_to(500)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('a table shown while scrolled down starts out with the groups before the visible one released', () => {
    scrolled = 130

    render_table()

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('the groups are worked out again when the window is resized', () => {
    render_table()
    scrolled = 130

    window.dispatchEvent(new Event('resize'))

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('the group headers are released in a view without column headers as well', () => {
    render_table({ with_column_headers: false })

    scroll_to(90)

    expect(
      group_rows.map(([header_row]) => header_row.classList.contains('scrolled_past'))
    ).toEqual([true, true, false])
  })

  test('rows folded away do not get in the way', () => {
    render_table({ folded_rows: true })

    scroll_to(130)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('a table in a container scrolls below the top edge of the container', () => {
    render_table({ in_container: true })

    scroll_to(130)

    expect(sticky_rows_released()).toEqual([
      [true, true],
      [true, true],
      [false, false]
    ])
  })

  test('a table replaced by a view reload no longer reacts to scrolls', () => {
    const replaced_table = render_table()
    render_table()

    // Put it back: if its listeners were still there, it would react to the scroll again
    document.body.appendChild(replaced_table)
    scroll_to(130)

    expect(replaced_table.querySelectorAll('.scrolled_past')).toHaveLength(0)
  })
})
