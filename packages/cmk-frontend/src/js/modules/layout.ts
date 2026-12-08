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

// Keeps the column headers of every group of a table sticking right below the group header
// preceding them. The table is expected to hold a row with the sticky group header cell
// (`tr.groupheader`) per group, each directly followed by the row of the column headers. The
// offset is set on that row, as every group has its own.
export function sync_column_header_offsets(table: HTMLElement) {
  if (!(table instanceof HTMLTableElement)) {
    return
  }
  const groups: StickyGroup[] = []
  for (const row of Array.from(table.rows)) {
    const header = row.classList.contains('groupheader') ? row.cells[0] : undefined
    const column_headers = row.nextElementSibling
    if (
      header &&
      column_headers instanceof HTMLElement &&
      column_headers.querySelector(':scope > th')
    ) {
      groups.push({ header, column_headers })
    }
  }
  keep_column_headers_below(groups)
}
