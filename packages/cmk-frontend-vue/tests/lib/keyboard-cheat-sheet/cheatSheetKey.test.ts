/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, expect, test, vi } from 'vitest'

import {
  isAnyCheatSheetVisible,
  isCheatSheetVisible,
  showCheatSheet,
  subscribeAnyCheatSheetVisible,
  subscribeCheatSheetVisible
} from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

afterEach(() => {
  vi.restoreAllMocks()
  showCheatSheet(false)
})

test('the sheet is shown until it is hidden again', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)
  expect(isCheatSheetVisible()).toBe(true)
  showCheatSheet(false)
  expect(isCheatSheetVisible()).toBe(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})

test('asking twice for the same state tells nobody again', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)
  showCheatSheet(true)

  expect(seen).toEqual([true])
  unsubscribe()
})

test('Alt+K no longer shows the sheet', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', altKey: true }))

  expect(isCheatSheetVisible()).toBe(false)
})

test('a change is announced to the top window, for the key hints there', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)
  expect(isAnyCheatSheetVisible()).toBe(true)
  showCheatSheet(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})

test('a nested frame does not announce its sheet to the top window', () => {
  vi.spyOn(window, 'parent', 'get').mockReturnValue({} as Window)
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)

  expect(seen).toEqual([])
  unsubscribe()
})
