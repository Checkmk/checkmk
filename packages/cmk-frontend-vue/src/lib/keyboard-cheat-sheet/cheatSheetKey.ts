/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { exposeKeyboardHelp } from 'cmk-ui-library/lib/keyboardHelp'
import { type Ref, onBeforeUnmount, ref } from 'vue'

type Subscriber = (state: boolean) => void

const TOGGLE_KEY = 'k'

export const CHEAT_SHEET_COMBO: readonly string[] = ['Alt', TOGGLE_KEY]

const visibleSubscribers = new Set<Subscriber>()
let visible = false
let listening = false

function sameOriginParent(frame: Window): Window | null {
  if (frame.parent === frame) {
    return null
  }
  try {
    return frame.parent.location.origin === window.location.origin ? frame.parent : null
  } catch {
    return null
  }
}

export function cheatSheetHost(): Window {
  let host: Window = window
  for (let parent = sameOriginParent(host); parent !== null; parent = sameOriginParent(host)) {
    host = parent
  }
  return host
}

export function isCheatSheetHost(): boolean {
  return cheatSheetHost() === window
}

export function showCheatSheet(next: boolean): void {
  if (next === visible) {
    return
  }
  visible = next
  for (const subscriber of visibleSubscribers) {
    subscriber(visible)
  }
}

export function toggleCheatSheet(): void {
  showCheatSheet(!visible)
}

function closeCheatSheet(): void {
  if (visible) {
    showCheatSheet(false)
  }
}

export function isCheatSheetVisible(): boolean {
  return visible
}

function registerToggleKey(): void {
  const { _t } = usei18n()
  const shortcuts = new KeyShortcutService(window, null, document.getElementsByTagName('iframe'))
  shortcuts.on(
    {
      key: [TOGGLE_KEY],
      alt: true,
      preventDefault: true,
      ignoreRepeat: true,
      scope: _t('Main menu'),
      description: _t('Keyboard navigation')
    },
    toggleCheatSheet
  )
  shortcuts.on(
    { key: ['Escape'], scope: _t('Main menu'), description: _t('Close keyboard navigation') },
    closeCheatSheet
  )
}

export function listenForCheatSheetKeys(): void {
  if (listening) {
    return
  }
  listening = true
  exposeKeyboardHelp()
  if (!isCheatSheetHost()) {
    return
  }
  if (document.body) {
    registerToggleKey()
  } else {
    document.addEventListener('DOMContentLoaded', registerToggleKey, { once: true })
  }
}

export function subscribeCheatSheetVisible(subscriber: Subscriber): () => void {
  visibleSubscribers.add(subscriber)
  return () => {
    visibleSubscribers.delete(subscriber)
  }
}

export function useCheatSheetVisible(): Ref<boolean> {
  const state = ref(visible)
  const subscriber: Subscriber = (next) => {
    state.value = next
  }
  visibleSubscribers.add(subscriber)
  onBeforeUnmount(() => {
    visibleSubscribers.delete(subscriber)
  })
  return state
}
