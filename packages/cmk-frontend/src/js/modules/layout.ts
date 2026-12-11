/**
 * Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

export async function insert_before(
  elementToMove: HTMLElement,
  options: { [key: string]: string }
) {
  if (!('targetElementId' in options)) {
    throw new Error("Missing required option 'targetElementId'")
  }
  const targetElementId = options['targetElementId']
  const targetElement = document.getElementById(targetElementId)
  const parentElement = targetElement?.parentNode
  if (parentElement && elementToMove && targetElement && elementToMove !== parentElement) {
    parentElement.insertBefore(elementToMove, targetElement)
  }
}

// A sticky group header and the element holding the column headers that stick below it
type StickyGroup = { header: HTMLElement; column_headers: HTMLElement }

// Keeps the column headers of each group sticking right below the visible part of its group
// header. The group headers can be taller than their default height, e.g. when the host labels
// they show wrap onto several lines, and they can differ from group to group. A group header
// sticks at a top that is zero or negative, so only the part below the top edge of the page is
// visible.
//
// All groups share one observer, which reports the changes of all headers at once. So all heights
// are read before any is written, instead of forcing a layout per group.
function keep_column_headers_below(groups: StickyGroup[]) {
  disconnect_observers_of_detached_headers()
  if (groups.length === 0) {
    return
  }
  const observer = new ResizeObserver(() => {
    const visible_heights = groups.map(
      ({ header }) =>
        header.getBoundingClientRect().height + (parseFloat(getComputedStyle(header).top) || 0)
    )
    groups.forEach(({ column_headers }, index) => {
      column_headers.style.setProperty('--column-header-top', `${visible_heights[index]}px`)
    })
  })
  groups.forEach(({ header }) => observer.observe(header))
  observers.set(observer, groups[0].header)
}

// The observers of the group headers, each with one of the headers it watches. A view reload
// replaces the tables with all their headers, but their observers would stay and pile up with every
// reload. So the observers of the replaced headers are disconnected when the next ones register.
const observers = new Map<ResizeObserver, HTMLElement>()

function disconnect_observers_of_detached_headers() {
  observers.forEach((header, observer) => {
    if (!header.isConnected) {
      observer.disconnect()
      observers.delete(observer)
    }
  })
}

// Keeps the column headers of every group of a box layout sticking right below the group header
// preceding them. The node is expected to be the box layout table. Each group header table in it
// is directly followed by the table holding the column headers.
export function sync_box_column_header_offsets(box_layout: HTMLElement) {
  keep_column_headers_below(
    Array.from(box_layout.querySelectorAll<HTMLElement>('table.groupheader'), (header) => ({
      header,
      column_headers: header.nextElementSibling as HTMLElement
    }))
  )
}

// The column headers are missing if the view is configured to not show them
type Group = { row: HTMLTableRowElement; header: HTMLElement; column_headers?: HTMLElement }

// Keeps the column headers of every group of a table sticking right below the group header
// preceding them. The table is expected to hold a row with the sticky group header cell
// (`tr.groupheader`) per group, optionally followed by the row of the column headers. A group
// without a header row, because its header is empty, is not handled. The offset is set on the row
// of the column headers, as every group has its own.
//
// The sticky cells of a table are only released at its end, not at the end of their group. So the
// ones of the groups scrolled past are released by hand, as they would show up behind the ones of
// the current group otherwise, if those are not as tall.
export function sync_column_header_offsets(table: HTMLElement) {
  if (!(table instanceof HTMLTableElement)) {
    return
  }
  const groups: Group[] = []
  for (const row of Array.from(table.rows)) {
    const header = row.classList.contains('groupheader') ? row.cells[0] : undefined
    if (!header) {
      continue
    }
    const next_row = row.nextElementSibling
    const column_headers =
      next_row instanceof HTMLElement && next_row.querySelector(':scope > th')
        ? next_row
        : undefined
    groups.push({ row, header, column_headers })
  }
  if (groups.length > 1) {
    release_groups_scrolled_past(table, groups)
  }
  keep_column_headers_below(
    groups.flatMap(({ header, column_headers }) =>
      column_headers ? [{ header, column_headers }] : []
    )
  )
}

// Releases the sticky cells of all groups before the current one, so they stay where they are,
// above the view. The current group is the one of the topmost visible row, i.e. the first row
// that ends below the top edge of the area the table scrolls in.
//
// This is worked out when the view scrolls, instead of observing the rows. Watching the group
// headers cross the top edge misses a scroll that jumps over whole groups at once, e.g. dragging
// the scrollbar or "End". Watching all rows does not, but with thousands of rows it makes every
// frame of a scroll noticeably slower. Only the group header rows are looked at here, as they are
// always displayed, unlike the rows folded away in a group of services.
//
// The sticky cells of a group are released once its last row has left the view. Rows that are
// covered by the sticky cells still count as in view, so the sticky cells of a group stay while
// the header of the next one slides up over them, for as long as they are tall themselves. So the
// tail of a taller previous header can show below the next one for up to its own height of
// scrolling. Without releasing it would stay for the whole next group.
function release_groups_scrolled_past(table: HTMLTableElement, groups: Group[]) {
  abort_listeners_of_detached_tables()
  const scroll_container = find_scroll_container(table)
  const scroll_events = scroll_container ?? window
  const controller = new AbortController()
  listeners.set(table, controller)
  let current_group = 0

  function update() {
    if (!table.isConnected) {
      controller.abort()
      listeners.delete(table)
      return
    }
    const top_edge = scroll_container
      ? scroll_container.getBoundingClientRect().top + scroll_container.clientTop
      : 0
    const group = find_current_group(table, groups, top_edge)
    if (group === undefined || group === current_group) {
      return
    }
    groups.forEach(({ row, column_headers }, index) => {
      row.classList.toggle('scrolled_past', index < group)
      column_headers?.classList.toggle('scrolled_past', index < group)
    })
    current_group = group
  }

  scroll_events.addEventListener('scroll', update, { passive: true, signal: controller.signal })
  window.addEventListener('resize', update, { passive: true, signal: controller.signal })
  update()
}

// The listeners of the tables that release their groups by hand. The container the table scrolls
// in outlives a table that a view reload replaced, and its listener would keep the whole table
// alive. A table that is replaced gets no scroll or resize event anymore, so the listeners of the
// replaced ones are dropped when the next table registers its own.
const listeners = new Map<HTMLTableElement, AbortController>()

function abort_listeners_of_detached_tables() {
  listeners.forEach((controller, table) => {
    if (!table.isConnected) {
      controller.abort()
      listeners.delete(table)
    }
  })
}

// The nearest ancestor the element scrolls in, which is also the one its sticky cells stick to.
// Without one, the page itself scrolls.
function find_scroll_container(element: HTMLElement): HTMLElement | undefined {
  for (
    let parent = element.parentElement;
    parent && parent !== document.body && parent !== document.documentElement;
    parent = parent.parentElement
  ) {
    if (/^(auto|scroll|hidden|overlay)$/.test(getComputedStyle(parent).overflowY)) {
      return parent
    }
  }
  return undefined
}

// The index of the group of the topmost visible row. Not defined while no row of the table is in
// view, i.e. while it is scrolled out of sight.
function find_current_group(
  table: HTMLTableElement,
  groups: Group[],
  top_edge: number
): number | undefined {
  // Binary search for the first group header row ending below the top edge
  let first = 0
  let end = groups.length
  while (first < end) {
    const middle = Math.floor((first + end) / 2)
    if (groups[middle].row.getBoundingClientRect().bottom > top_edge) {
      end = middle
    } else {
      first = middle + 1
    }
  }
  if (first === groups.length) {
    // All group headers are above the edge, so the rows in view belong to the last group
    return table.getBoundingClientRect().bottom > top_edge ? groups.length - 1 : undefined
  }
  // If that group header starts below the edge as well, the rows above it, of the group before,
  // are in view
  return first > 0 && groups[first].row.getBoundingClientRect().top > top_edge ? first - 1 : first
}
