/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { getKeyboardHelp } from 'cmk-ui-library/lib/keyboardHelp'
import { afterEach, beforeAll, expect, test, vi } from 'vitest'

import {
  isCheatSheetHost,
  isCheatSheetVisible,
  listenForCheatSheetKeys,
  showCheatSheet,
  subscribeCheatSheetVisible
} from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

function press(key: string, init: KeyboardEventInit = {}): KeyboardEvent {
  const event = new KeyboardEvent('keydown', { key, cancelable: true, ...init })
  window.dispatchEvent(event)
  window.dispatchEvent(new KeyboardEvent('keyup', { key, ...init }))
  return event
}

function pressAltK(init: KeyboardEventInit = {}): KeyboardEvent {
  return press('k', { altKey: true, ...init })
}

beforeAll(() => {
  listenForCheatSheetKeys()
})

afterEach(() => {
  vi.restoreAllMocks()
  document.querySelectorAll('iframe').forEach((frame) => frame.remove())
  showCheatSheet(false)
})

test('Alt+K opens the sheet and a second Alt+K closes it', () => {
  pressAltK()
  expect(isCheatSheetVisible()).toBe(true)

  pressAltK()
  expect(isCheatSheetVisible()).toBe(false)
})

test('the sheet stays open after the keys are released', () => {
  pressAltK()
  window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Alt' }))

  expect(isCheatSheetVisible()).toBe(true)
})

test('a key held down does not toggle the sheet back and forth', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', altKey: true }))
  pressAltK({ repeat: true })

  expect(isCheatSheetVisible()).toBe(true)
})

test('Alt+K keeps the browser from acting on it', () => {
  expect(pressAltK().defaultPrevented).toBe(true)
})

test('Ctrl+Alt+K is no Alt+K', () => {
  pressAltK({ ctrlKey: true })

  expect(isCheatSheetVisible()).toBe(false)
})

test('Esc closes the open sheet and leaves the key to other handlers', () => {
  pressAltK()

  const escape = press('Escape')

  expect(isCheatSheetVisible()).toBe(false)
  expect(escape.defaultPrevented).toBe(false)
})

test('Esc does not open a closed sheet', () => {
  press('Escape')

  expect(isCheatSheetVisible()).toBe(false)
})

test('Alt+K pressed inside a frame toggles the sheet as well', async () => {
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  // The shortcut service attaches to an added iframe from a MutationObserver callback
  await Promise.resolve()
  const frameWindow = frame.contentWindow as Window & typeof globalThis

  frameWindow.dispatchEvent(new frameWindow.KeyboardEvent('keydown', { key: 'k', altKey: true }))

  expect(isCheatSheetVisible()).toBe(true)
})

test('Alt+K pressed inside a frame nested in a frame toggles the sheet as well', async () => {
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  await Promise.resolve()
  const nested = frame.contentDocument!.createElement('iframe')
  frame.contentDocument!.body.appendChild(nested)
  await Promise.resolve()
  const nestedWindow = nested.contentWindow as Window & typeof globalThis

  nestedWindow.dispatchEvent(new nestedWindow.KeyboardEvent('keydown', { key: 'k', altKey: true }))

  expect(isCheatSheetVisible()).toBe(true)
})

test('Alt+K is listed on the sheet', () => {
  expect(getKeyboardHelp()).toContainEqual(
    expect.objectContaining({ kind: 'shortcut', combo: ['Alt', 'k'] })
  )
})

test('only the topmost Checkmk window owns the sheet', () => {
  const host = { location: { origin: window.location.origin } }
  Object.assign(host, { parent: host })
  vi.spyOn(window, 'parent', 'get').mockReturnValue(host as unknown as Window)

  expect(isCheatSheetHost()).toBe(false)
})

test('subscribers hear when the sheet opens and closes', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)
  showCheatSheet(true)
  showCheatSheet(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})
