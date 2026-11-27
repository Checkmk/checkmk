/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { type WatchSource, onBeforeUnmount, watch } from 'vue'

// The popup shown last on the page, by the function that closes it.
let closeShown: (() => void) | null = null

/**
 * Shows the popups of the dashboard's widgets one at a time: a link menu or tooltip that shows
 * closes the one shown before, in its own widget or in another.
 */
export function useSinglePopup(shown: WatchSource<boolean>, close: () => void): void {
  watch(shown, (isShown) => {
    if (isShown) {
      if (closeShown !== close) {
        closeShown?.()
      }
      closeShown = close
    } else if (closeShown === close) {
      closeShown = null
    }
  })
  onBeforeUnmount(() => {
    if (closeShown === close) {
      closeShown = null
    }
  })
}
