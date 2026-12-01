/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen, within } from '@testing-library/vue'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type KeyboardHelpEntry, registerKeyboardHelp } from 'cmk-ui-library/lib/keyboardHelp'
import { afterEach, expect, test } from 'vitest'
import { nextTick } from 'vue'

import KeyboardCheatSheet from '@/lib/keyboard-cheat-sheet/KeyboardCheatSheet.vue'
import { isCheatSheetVisible, showCheatSheet } from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

function t(value: string): TranslatedString {
  return value as TranslatedString
}

const SCOPE = t('Test scope')
const ALL_KINDS = ['shortcut', 'widget', 'hint'] as const
const ENTRY: KeyboardHelpEntry = {
  kind: 'shortcut',
  scope: SCOPE,
  combo: ['Ctrl', 'k'],
  description: t('Open search')
}

let unregister: (() => void) | null = null

afterEach(() => {
  unregister?.()
  unregister = null
  showCheatSheet(false)
  document.querySelectorAll('iframe').forEach((frame) => frame.remove())
})

async function show(
  entries: KeyboardHelpEntry[],
  kinds: readonly KeyboardHelpEntry['kind'][] = ALL_KINDS
): Promise<void> {
  unregister = registerKeyboardHelp(entries)
  render(KeyboardCheatSheet, { props: { kinds } })
  showCheatSheet(true)
  await nextTick()
  await nextTick()
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.lib-keyboard-cheat-sheet__row')]
}

test('is a dialog titled "Keyboard navigation" while it is shown', async () => {
  await show([ENTRY])

  expect(screen.getByRole('dialog', { name: 'Keyboard navigation' })).toBeInTheDocument()
})

test('is not there while it is hidden', () => {
  unregister = registerKeyboardHelp([ENTRY])
  render(KeyboardCheatSheet, { props: { kinds: ALL_KINDS } })

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

test('the X icon closes it', async () => {
  await show([ENTRY])

  const dialog = screen.getByRole('dialog')
  await fireEvent.click(within(dialog).getAllByRole('button', { name: 'Close' })[0]!)

  expect(isCheatSheetVisible()).toBe(false)
})

test('the Close button closes it', async () => {
  await show([ENTRY])

  const dialog = screen.getByRole('dialog')
  await fireEvent.click(within(dialog).getAllByRole('button', { name: 'Close' })[1]!)

  expect(isCheatSheetVisible()).toBe(false)
})

test('Esc closes it', async () => {
  await show([ENTRY])

  await fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })

  expect(isCheatSheetVisible()).toBe(false)
})

test('follows the entries a frame registers while it is open', async () => {
  let frameEntries: KeyboardHelpEntry[] = []
  let frameChanged: () => void = () => {}
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  Object.assign(frame.contentWindow as Window, {
    cmkKeyboardHelp: {
      entries: () => frameEntries,
      subscribe: (callback: () => void) => {
        frameChanged = callback
        return () => {}
      }
    }
  })
  await show([ENTRY])

  frameEntries = [{ ...ENTRY, combo: ['Tab'], description: t('Navigate through elements') }]
  frameChanged()
  await nextTick()

  expect(screen.getByText('Navigate through elements')).toBeInTheDocument()
})

test('a row shows the keys first and the explanation after them', async () => {
  await show([ENTRY])

  const [row] = rows()
  expect(row).toHaveTextContent(/^\s*Ctrl\s*\+\s*K\s*Open search\s*$/)
  expect(screen.getByText('Test scope')).toBeInTheDocument()
})

test('alternative combinations of the same action share one row', async () => {
  await show([
    { kind: 'shortcut', scope: SCOPE, combo: ['ArrowDown'], description: t('Move focus') },
    { kind: 'shortcut', scope: SCOPE, combo: ['ArrowUp'], description: t('Move focus') }
  ])

  expect(rows()).toHaveLength(1)
  expect(rows()[0]).toHaveTextContent(/↓\s*\/\s*↑/)
})

test('a shortcut with details offers them behind an info icon', async () => {
  await show([
    {
      kind: 'shortcut',
      scope: SCOPE,
      combo: ['Tab'],
      description: t('Navigate through elements'),
      details: t('Moves the focus to the next interactive element')
    },
    ENTRY
  ])

  const [tab, search] = rows()
  expect(tab!.querySelector('.cmk-help-text__icon')).not.toBeNull()
  expect(search!.querySelector('.cmk-help-text__icon')).toBeNull()
})

test('marks a shortcut without description as undocumented', async () => {
  await show([{ kind: 'shortcut', scope: SCOPE, combo: ['Ctrl', 'Enter'], description: undefined }])

  expect(screen.getByText('undocumented')).toBeInTheDocument()
})

test('renders the bracketed keys of a hint as key caps', async () => {
  await show([
    { kind: 'hint', scope: SCOPE, combo: [], description: t('Press [Enter] on a host name') }
  ])

  expect(screen.getByText('↵')).toBeInTheDocument()
  expect(screen.getByText(/on a host name/)).toBeInTheDocument()
})

test('shows only the kinds it was asked for', async () => {
  await show(
    [
      { kind: 'shortcut', scope: SCOPE, combo: ['/'], description: t('Focus search') },
      { kind: 'widget', scope: SCOPE, combo: [' '], description: t('Toggle') }
    ],
    ['shortcut']
  )

  expect(screen.getByText('Focus search')).toBeInTheDocument()
  expect(screen.queryByText('Toggle')).not.toBeInTheDocument()
})

test('lists the main menu first, whatever registered first', async () => {
  await show([
    { kind: 'shortcut', scope: t('Views'), combo: ['Tab'], description: t('Next element') },
    { kind: 'shortcut', scope: t('Main menu'), combo: ['Alt', 'm'], description: t('Monitor') }
  ])

  const scopes = [...document.querySelectorAll('.lib-keyboard-cheat-sheet__scope')].map((heading) =>
    heading.textContent?.trim()
  )
  expect(scopes).toEqual(['Main menu', 'Views'])
})

test('fills the left column before the right one', async () => {
  await show(
    ['a', 'b', 'c', 'd', 'e'].map(
      (key): KeyboardHelpEntry => ({
        kind: 'shortcut',
        scope: SCOPE,
        combo: [key],
        description: t(`Row ${key}`)
      })
    )
  )

  const list = document.querySelector<HTMLElement>('.lib-keyboard-cheat-sheet__rows')
  expect(list?.style.gridTemplateRows).toBe('repeat(3, auto)')
})
