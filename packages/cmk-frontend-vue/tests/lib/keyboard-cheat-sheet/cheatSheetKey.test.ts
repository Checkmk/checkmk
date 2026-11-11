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

/** The tracker is a page-lifetime singleton. */
afterEach(() => {
  vi.restoreAllMocks()
  releaseAlt()
  showCheatSheet(false)
})

function pressAltK(): void {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', altKey: true }))
}

function releaseK(): void {
  window.dispatchEvent(new KeyboardEvent('keyup', { key: 'k', altKey: true }))
}

function releaseAlt(): void {
  window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Alt', altKey: false }))
}

test('Alt+K shows the sheet for as long as Alt stays down', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeCheatSheetVisible((visible) => seen.push(visible))

  pressAltK()
  expect(isCheatSheetVisible()).toBe(true)
  releaseK()
  expect(isCheatSheetVisible()).toBe(true)
  releaseAlt()
  expect(isCheatSheetVisible()).toBe(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})

test('Alt on its own shows nothing', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true }))

  expect(isCheatSheetVisible()).toBe(false)
})

test('a second K while Alt is still down does not keep the sheet up', () => {
  pressAltK()
  releaseK()
  pressAltK()
  releaseK()
  releaseAlt()

  expect(isCheatSheetVisible()).toBe(false)
})

test('key repeat of a held K does not keep the sheet up', () => {
  pressAltK()
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', altKey: true, repeat: true }))
  releaseAlt()

  expect(isCheatSheetVisible()).toBe(false)
})

test('losing the focus hides the sheet, because no keyup will arrive', () => {
  pressAltK()
  window.dispatchEvent(new Event('blur'))

  expect(isCheatSheetVisible()).toBe(false)
})

test('a change is announced to the top window, for the key hints there', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  pressAltK()
  expect(isAnyCheatSheetVisible()).toBe(true)
  releaseAlt()

  expect(seen).toEqual([true, false])
  unsubscribe()
})

const HELD_MESSAGE = 'cmk-keyboard-cheat-sheet-held'

function tellHeldFromChildFrame(held: boolean): void {
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  window.dispatchEvent(
    new MessageEvent('message', {
      data: { source: HELD_MESSAGE, held },
      origin: window.location.origin,
      source: frame.contentWindow
    })
  )
  frame.remove()
}

test('Alt+K held in a nested frame shows the sheet here', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  tellHeldFromChildFrame(true)
  expect(isCheatSheetVisible()).toBe(true)
  tellHeldFromChildFrame(false)
  expect(isCheatSheetVisible()).toBe(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})

test('messages from another origin or of another kind are ignored', () => {
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  window.dispatchEvent(
    new MessageEvent('message', {
      data: { source: HELD_MESSAGE, held: true },
      origin: 'https://other.example',
      source: frame.contentWindow
    })
  )
  window.dispatchEvent(
    new MessageEvent('message', {
      data: { source: 'something-else', held: true },
      origin: window.location.origin,
      source: frame.contentWindow
    })
  )
  frame.remove()

  expect(isCheatSheetVisible()).toBe(false)
})

test('a nested frame hands Alt+K to its parent instead of announcing it to the top window', () => {
  const postMessage = vi.fn()
  vi.spyOn(window, 'parent', 'get').mockReturnValue({ postMessage } as unknown as Window)
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  pressAltK()
  releaseAlt()

  expect(postMessage.mock.calls).toEqual([
    [{ source: HELD_MESSAGE, held: true }, window.location.origin],
    [{ source: HELD_MESSAGE, held: false }, window.location.origin]
  ])
  expect(seen).toEqual([])
  unsubscribe()
})

test('showing the sheet keeps it up until it is hidden again', () => {
  const seen: boolean[] = []
  const unsubscribe = subscribeAnyCheatSheetVisible((visible) => seen.push(visible))

  showCheatSheet(true)
  expect(isCheatSheetVisible()).toBe(true)
  showCheatSheet(false)
  expect(isCheatSheetVisible()).toBe(false)

  expect(seen).toEqual([true, false])
  unsubscribe()
})
