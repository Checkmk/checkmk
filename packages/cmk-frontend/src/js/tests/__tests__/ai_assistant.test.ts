/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { beforeEach, expect, test } from '@jest/globals'

import {
  follow_default_open_state,
  reserve_panel_space_before_first_paint
} from '@/modules/ai_assistant'

const OPEN_STORAGE_KEY = 'cmk-ai-assistant-open'

function loadPage(): void {
  follow_default_open_state()
  reserve_panel_space_before_first_paint()
}

function openTabWithReferrer(referrer: string): void {
  sessionStorage.clear()
  document.documentElement.removeAttribute('style')
  Object.defineProperty(document, 'referrer', { value: referrer, configurable: true })
  loadPage()
}

function openNewTab(): void {
  openTabWithReferrer(`${window.location.origin}/check_mk/view.py`)
}

function openTabFromBookmark(): void {
  openTabWithReferrer('')
}

function togglePanel(open: boolean): void {
  sessionStorage.setItem(OPEN_STORAGE_KEY, String(open))
  window.dispatchEvent(new Event('cmk-ai-assistant-open-changed'))
}

function switchToTab(open: boolean): void {
  sessionStorage.setItem(OPEN_STORAGE_KEY, String(open))
  window.dispatchEvent(new Event('focus'))
}

function panelIsOpen(): boolean {
  return sessionStorage.getItem(OPEN_STORAGE_KEY) === 'true'
}

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  document.documentElement.removeAttribute('style')
})

test('a tab opened after toggling the panel open shows it open', () => {
  loadPage()
  togglePanel(true)

  openNewTab()

  expect(panelIsOpen()).toBe(true)
})

test('a tab opened from a tab the user switched to takes the state of that tab', () => {
  loadPage()
  togglePanel(false)
  switchToTab(true)

  openNewTab()

  expect(panelIsOpen()).toBe(true)
})

test('a tab opened from a bookmark shows the panel closed whatever the last tab had', () => {
  loadPage()
  togglePanel(true)

  openTabFromBookmark()

  expect(panelIsOpen()).toBe(false)
})

test('a tab that reloads while another tab has the focus keeps its own state', () => {
  loadPage()
  togglePanel(true)
  sessionStorage.setItem(OPEN_STORAGE_KEY, 'false')

  loadPage()

  expect(panelIsOpen()).toBe(false)
})

test('a new tab that shows the panel open reserves its space before the first paint', () => {
  localStorage.setItem('cmk-ai-assistant-width', '400')
  loadPage()
  togglePanel(true)

  openNewTab()

  expect(document.documentElement.style.getPropertyValue('--main-area-inset-right')).toBe(
    'calc(400px + var(--dimension-2))'
  )
})
