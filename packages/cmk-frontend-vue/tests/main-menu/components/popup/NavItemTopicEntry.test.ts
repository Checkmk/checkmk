/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import type { NavItemTopicEntry as Entry } from 'cmk-shared-typing/typescript/main_menu'
import { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { vi } from 'vitest'

import { isCheatSheetVisible, showCheatSheet } from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

import NavItemTopicEntry from '@/main-menu/components/popup/NavItemTopicEntry.vue'
import { MainMenuService } from '@/main-menu/lib/main-menu-service'
import { mainMenuKey } from '@/main-menu/provider/main-menu'

useMswServer(
  untypedHttp.get('*/ajax_sidebar_get_messages.py', () =>
    HttpResponse.json({
      result_code: 0,
      result: {
        hint_messages: { type: 'gui_hint', title: '', text: '', count: 0 },
        popup_messages: []
      }
    })
  ),
  untypedHttp.get('*/ajax_sidebar_get_unack_incomp_werks.py', () =>
    HttpResponse.json({ result_code: 0, result: { count: 0, text: '', tooltip: '' } })
  )
)

const KEYBOARD_SHORTCUTS: Entry = {
  id: 'keyboard_shortcuts',
  title: 'Keyboard shortcuts',
  reveals_keyboard_help: true,
  sort_index: 80
}

afterEach(() => {
  showCheatSheet(false)
})

function renderEntry(entry: Entry) {
  const mainMenu = new MainMenuService([], [], new KeyShortcutService(window))
  const close = vi.spyOn(mainMenu, 'close')
  const view = render(NavItemTopicEntry, {
    global: { provide: { [mainMenuKey]: mainMenu } },
    props: { entry, navItemId: 'help' }
  })
  return { close, ...view }
}

test('shows the keyboard help while the pointer is on the entry', async () => {
  renderEntry(KEYBOARD_SHORTCUTS)

  await userEvent.hover(screen.getByText('Keyboard shortcuts'))
  expect(isCheatSheetVisible()).toBe(true)

  await userEvent.unhover(screen.getByText('Keyboard shortcuts'))
  expect(isCheatSheetVisible()).toBe(false)
})

test('shows the keyboard help while the entry has the focus', async () => {
  renderEntry(KEYBOARD_SHORTCUTS)

  await userEvent.tab()
  expect(isCheatSheetVisible()).toBe(true)

  await userEvent.tab()
  expect(isCheatSheetVisible()).toBe(false)
})

test('keeps the keyboard help while the focus stays after the pointer left', async () => {
  renderEntry(KEYBOARD_SHORTCUTS)

  await userEvent.click(screen.getByText('Keyboard shortcuts'))
  await userEvent.unhover(screen.getByText('Keyboard shortcuts'))

  expect(isCheatSheetVisible()).toBe(true)
})

test('keeps the keyboard help while the pointer stays after the focus left', async () => {
  renderEntry(KEYBOARD_SHORTCUTS)

  await userEvent.hover(screen.getByText('Keyboard shortcuts'))
  await userEvent.tab()
  await userEvent.tab()

  expect(isCheatSheetVisible()).toBe(true)
})

test('a click on the entry neither closes the menu nor navigates', async () => {
  const { close } = renderEntry(KEYBOARD_SHORTCUTS)

  await userEvent.click(screen.getByText('Keyboard shortcuts'))

  expect(close).not.toHaveBeenCalled()
  expect(window.location.hash).toBe('')
})

test('hides the keyboard help when the menu closes under the pointer', async () => {
  const { unmount } = renderEntry(KEYBOARD_SHORTCUTS)
  await userEvent.hover(screen.getByText('Keyboard shortcuts'))

  unmount()

  expect(isCheatSheetVisible()).toBe(false)
})

test('an ordinary entry leaves the keyboard help alone', async () => {
  const { close } = renderEntry({
    id: 'user_manual',
    title: 'User Guide',
    url: 'x',
    sort_index: 30
  })

  await userEvent.hover(screen.getByText('User Guide'))

  expect(isCheatSheetVisible()).toBe(false)
  expect(close).not.toHaveBeenCalled()
})
