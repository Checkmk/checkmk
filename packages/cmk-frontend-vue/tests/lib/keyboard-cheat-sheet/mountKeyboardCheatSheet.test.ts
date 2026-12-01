/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest'

const ROOT_ID = 'lib-keyboard-cheat-sheet-root'

beforeAll(async () => {
  await import('@/lib/keyboard-cheat-sheet/KeyboardCheatSheet.vue')
}, 60_000)

beforeEach(() => {
  vi.resetModules()
})

afterEach(() => {
  vi.restoreAllMocks()
  document.getElementById(ROOT_ID)?.remove()
})

async function loadWithShownSheet(): Promise<void> {
  await import('@/lib/keyboard-cheat-sheet/keyboardCheatSheet')
  const { showCheatSheet } = await import('@/lib/keyboard-cheat-sheet/cheatSheetKey')
  showCheatSheet(true)
  await vi.dynamicImportSettled()
  await new Promise((resolve) => setTimeout(resolve, 0))
}

test('mounts the shown sheet in the top window', async () => {
  await loadWithShownSheet()

  expect(document.querySelectorAll(`#${ROOT_ID}`)).toHaveLength(1)
})

test('does not mount a sheet in a frame of the Checkmk window', async () => {
  const top = { location: { origin: window.location.origin } } as Window
  Object.assign(top, { parent: top })
  vi.spyOn(window, 'parent', 'get').mockReturnValue(top)

  await loadWithShownSheet()

  expect(document.getElementById(ROOT_ID)).toBeNull()
})

test('mounts the sheet when Checkmk itself is embedded in a page of another origin', async () => {
  const foreign = {
    get location(): Location {
      throw new DOMException('Blocked a frame', 'SecurityError')
    }
  } as Window
  vi.spyOn(window, 'parent', 'get').mockReturnValue(foreign)

  await loadWithShownSheet()

  expect(document.querySelectorAll(`#${ROOT_ID}`)).toHaveLength(1)
})

test('does not mount the sheet before it is shown', async () => {
  await import('@/lib/keyboard-cheat-sheet/keyboardCheatSheet')
  await vi.dynamicImportSettled()

  expect(document.getElementById(ROOT_ID)).toBeNull()
})
