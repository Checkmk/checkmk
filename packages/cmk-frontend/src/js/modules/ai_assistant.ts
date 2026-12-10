/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

const OPEN_STORAGE_KEY = 'cmk-ai-assistant-open'
const DEFAULT_OPEN_STORAGE_KEY = 'cmk-ai-assistant-open-default'
const OPEN_CHANGED_EVENT = 'cmk-ai-assistant-open-changed'
const POSITION_STORAGE_KEY = 'cmk-ai-assistant-position'
const WIDTH_STORAGE_KEY = 'cmk-ai-assistant-width'
const PANEL_MIN_WIDTH = 300
const PANEL_DEFAULT_SHARE = 0.3
const DOCK_POSITIONS = ['left', 'right']

function isOpen(): boolean {
  return sessionStorage.getItem(OPEN_STORAGE_KEY) === 'true'
}

function storedWidth(): number {
  const stored: unknown = JSON.parse(localStorage.getItem(WIDTH_STORAGE_KEY) ?? 'null')
  return typeof stored === 'number' && Number.isFinite(stored) && stored >= PANEL_MIN_WIDTH
    ? stored
    : Math.max(PANEL_MIN_WIDTH, Math.round(window.innerWidth * PANEL_DEFAULT_SHARE))
}

function storedPosition(): string {
  const stored: unknown = JSON.parse(localStorage.getItem(POSITION_STORAGE_KEY) ?? 'null')
  return typeof stored === 'string' && DOCK_POSITIONS.includes(stored) ? stored : 'right'
}

function openedFromThisSite(): boolean {
  // A tab opened from a bookmark or the address bar has no referrer from this
  // site and starts closed.

  try {
    return new URL(document.referrer).origin === window.location.origin
  } catch {
    return false
  }
}

// Browsers start most tabs opened from a link with an empty sessionStorage.
// Such a tab applies the default, which the focused tab keeps up to date. A
// link is always opened from the focused tab, so the new tab takes its state.
function applyDefaultOpenState(): void {
  try {
    if (sessionStorage.getItem(OPEN_STORAGE_KEY) !== null) {
      return
    }
    const defaultOpen =
      openedFromThisSite() && localStorage.getItem(DEFAULT_OPEN_STORAGE_KEY) === 'true'
    sessionStorage.setItem(OPEN_STORAGE_KEY, defaultOpen ? 'true' : 'false')
  } catch {
    return
  }
}

function updateDefaultOpenState(): void {
  try {
    localStorage.setItem(DEFAULT_OPEN_STORAGE_KEY, isOpen() ? 'true' : 'false')
  } catch {
    return
  }
}

export function follow_default_open_state() {
  window.addEventListener('focus', updateDefaultOpenState)
  window.addEventListener(OPEN_CHANGED_EVENT, updateDefaultOpenState)
  applyDefaultOpenState()
}

export function reserve_panel_space_before_first_paint() {
  try {
    if (!isOpen()) {
      return
    }
    document.documentElement.style.setProperty(
      `--main-area-inset-${storedPosition()}`,
      `calc(${storedWidth()}px + var(--dimension-2))`
    )
  } catch {
    return
  }
}
