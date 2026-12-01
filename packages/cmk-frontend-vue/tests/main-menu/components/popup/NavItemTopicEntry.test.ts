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

const KEYBOARD_NAVIGATION: Entry = {
  id: 'keyboard_navigation',
  title: 'Keyboard navigation',
  opens_keyboard_help: true,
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

test('shows Alt + K as its key hint', () => {
  renderEntry(KEYBOARD_NAVIGATION)

  const entry = screen.getByRole('link', { name: /Keyboard navigation/ })
  expect(entry).toHaveTextContent(/Keyboard navigation\s*Alt\s*\+\s*K/)
})

test('a click opens the keyboard help and closes the menu', async () => {
  const { close } = renderEntry(KEYBOARD_NAVIGATION)

  await userEvent.click(screen.getByText('Keyboard navigation'))

  expect(isCheatSheetVisible()).toBe(true)
  expect(close).toHaveBeenCalled()
  expect(window.location.hash).toBe('')
})

test('pointing at the entry leaves the keyboard help closed', async () => {
  renderEntry(KEYBOARD_NAVIGATION)

  await userEvent.hover(screen.getByText('Keyboard navigation'))

  expect(isCheatSheetVisible()).toBe(false)
})

test('an ordinary entry leaves the keyboard help alone', async () => {
  renderEntry({
    id: 'user_manual',
    title: 'User Guide',
    url: 'x',
    sort_index: 30
  })

  await userEvent.click(screen.getByText('User Guide'))

  expect(isCheatSheetVisible()).toBe(false)
  expect(screen.queryByText('Alt')).not.toBeInTheDocument()
})
