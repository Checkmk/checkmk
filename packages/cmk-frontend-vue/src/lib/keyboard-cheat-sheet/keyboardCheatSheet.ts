/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { type KeyboardHelpKind } from 'cmk-ui-library/lib/keyboardHelp'
import { createApp } from 'vue'

import {
  isCheatSheetHost,
  listenForCheatSheetKeys,
  subscribeCheatSheetVisible
} from './cheatSheetKey'

/** Drop `'widget'` to hide the keys of the focused widgets. */
const KINDS: readonly KeyboardHelpKind[] = ['shortcut', 'widget', 'hint']

let requested = false

async function mount(): Promise<void> {
  const { default: sheet } = await import('./KeyboardCheatSheet.vue')
  const container = document.createElement('div')
  container.id = 'lib-keyboard-cheat-sheet-root'
  document.body.appendChild(container)
  createApp(sheet, { kinds: KINDS }).mount(container)
}

function mountOnce(): void {
  if (requested || !isCheatSheetHost()) {
    return
  }
  requested = true
  if (document.body) {
    void mount()
  } else {
    document.addEventListener('DOMContentLoaded', () => void mount(), { once: true })
  }
}

listenForCheatSheetKeys()

subscribeCheatSheetVisible((visible) => {
  if (visible) {
    mountOnce()
  }
})
