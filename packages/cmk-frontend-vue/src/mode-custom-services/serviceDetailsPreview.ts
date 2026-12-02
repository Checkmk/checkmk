/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

export const PREVIEW_LIMIT = 5

/**
 * The rows a services table shows: all of them, or the first ones as a preview. Whoever acts on
 * the shown rows, such as offering a choice in them, uses this too, so both agree on what is shown.
 */
export function previewRows<Row>(rows: Row[], showAll: boolean): Row[] {
  return showAll ? rows : rows.slice(0, PREVIEW_LIMIT)
}
