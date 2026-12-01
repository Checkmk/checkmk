/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type KeyShortcut, KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { type KeyboardHelpEntry, getKeyboardHelp } from 'cmk-ui-library/lib/keyboardHelp'
import { afterEach, expect, test, vi } from 'vitest'

const shortcuts = new KeyShortcutService(window, null, document.getElementsByTagName('iframe'))
let registered: string[] = []

function t(value: string): TranslatedString {
  return value as TranslatedString
}

function entriesOf(scope: string): KeyboardHelpEntry[] {
  return getKeyboardHelp().filter((entry) => entry.scope === scope)
}

function on(shortcut: KeyShortcut): ReturnType<typeof vi.fn> {
  const callback = vi.fn()
  registered.push(shortcuts.on(shortcut, callback))
  return callback
}

function element<T extends HTMLElement>(html: string): T {
  const host = document.createElement('div')
  host.innerHTML = html
  document.body.appendChild(host)
  return host.firstElementChild as T
}

/** Returns whether the shortcut swallowed the key. */
function press(target: HTMLElement, key: string, init: KeyboardEventInit = {}): boolean {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init })
  target.dispatchEvent(event)
  // The service remembers which keys are down, so release it before the next press.
  target.dispatchEvent(new KeyboardEvent('keyup', { key, bubbles: true, ...init }))
  return event.defaultPrevented
}

afterEach(() => {
  shortcuts.remove(registered)
  registered = []
  document.body.innerHTML = ''
})

test('a bare printable shortcut leaves the character to whoever is typing', () => {
  const focusSearch = on({ key: ['/'], preventDefault: true })
  const input = element<HTMLInputElement>('<input type="text" />')

  const swallowed = press(input, '/')

  expect(focusSearch).not.toHaveBeenCalled()
  expect(swallowed).toBe(false)
})

test('a textarea and a select count as typing as well', () => {
  const focusSearch = on({ key: ['/'], preventDefault: true })

  press(element<HTMLTextAreaElement>('<textarea></textarea>'), '/')
  press(element<HTMLSelectElement>('<select></select>'), '/')

  expect(focusSearch).not.toHaveBeenCalled()
})

test('it still fires from an input holding no text, and from anything else', () => {
  const focusSearch = on({ key: ['/'], preventDefault: true })

  press(element<HTMLInputElement>('<input type="checkbox" />'), '/')
  press(element<HTMLButtonElement>('<button type="button"></button>'), '/')

  expect(focusSearch).toHaveBeenCalledTimes(2)
})

test('the keys a text field is meant to share still fire', () => {
  const escape = on({ key: ['Escape'] })
  const up = on({ key: ['ArrowUp'] })
  const ctrlK = on({ key: ['k'], ctrl: true })
  const input = element<HTMLInputElement>('<input type="text" />')

  press(input, 'Escape')
  press(input, 'ArrowUp')
  press(input, 'k', { ctrlKey: true })

  expect(escape).toHaveBeenCalledTimes(1)
  expect(up).toHaveBeenCalledTimes(1)
  expect(ctrlK).toHaveBeenCalledTimes(1)
})

test('a shortcut is on the cheat sheet from on() until remove()', () => {
  const service = new KeyShortcutService(window)
  const id = service.on(
    { key: ['k'], alt: true, scope: t('Main menu'), description: t('Toggle key hints') },
    () => {}
  )

  expect(entriesOf('Main menu')).toEqual([
    { kind: 'shortcut', scope: 'Main menu', combo: ['Alt', 'k'], description: 'Toggle key hints' }
  ])

  service.remove([id])
  expect(entriesOf('Main menu')).toEqual([])
})

test('a shortcut hands its details on to the cheat sheet', () => {
  const service = new KeyShortcutService(window)
  const id = service.on(
    {
      key: ['Tab'],
      scope: t('Views'),
      description: t('Navigate through elements'),
      details: t('Moves the focus to the next interactive element')
    },
    () => {}
  )

  expect(entriesOf('Views')[0]?.details).toBe('Moves the focus to the next interactive element')
  service.remove([id])
})

test('a shortcut without scope and description is listed as undocumented under "Other"', () => {
  const service = new KeyShortcutService(window)
  const id = service.on({ key: ['Enter'], ctrl: true }, () => {})

  expect(entriesOf('Other')).toEqual([
    { kind: 'shortcut', scope: 'Other', combo: ['Ctrl', 'Enter'], description: undefined }
  ])
  service.remove([id])
})

test('handing the same shortcut object to on() twice keeps both entries apart', () => {
  // ServiceBase.enableShortCuts() reuses the object.
  const service = new KeyShortcutService(window)
  const shortcut = { key: ['/'], ctrl: true, scope: t('Sidebar') }
  const first = service.on(shortcut, () => {})
  const second = service.on(shortcut, () => {})
  expect(entriesOf('Sidebar')).toHaveLength(2)

  service.remove([first])
  expect(entriesOf('Sidebar')).toHaveLength(1)

  service.remove([second])
  expect(entriesOf('Sidebar')).toHaveLength(0)
})

test('a key held while the window loses focus counts as released', () => {
  const escape = on({ key: ['Escape'] })
  const button = element<HTMLButtonElement>('<button type="button"></button>')

  button.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  window.dispatchEvent(new FocusEvent('blur'))
  press(button, 'a')

  expect(escape).toHaveBeenCalledTimes(1)
})

test('a key held while a listened-to iframe loses focus counts as released', async () => {
  const escape = on({ key: ['Escape'] })
  const frame = element<HTMLIFrameElement>('<iframe></iframe>')
  // The service attaches its listeners to an added iframe from a MutationObserver callback
  await Promise.resolve()
  const body = frame.contentDocument!.body

  body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  frame.contentWindow!.dispatchEvent(new FocusEvent('blur'))
  press(body, 'a')

  expect(escape).toHaveBeenCalledTimes(1)
})

test('a shortcut fires from a frame nested inside a listened-to iframe', async () => {
  const escape = on({ key: ['Escape'] })
  const frame = element<HTMLIFrameElement>('<iframe></iframe>')
  await Promise.resolve()
  const nested = frame.contentDocument!.createElement('iframe')
  frame.contentDocument!.body.appendChild(nested)
  await Promise.resolve()

  press(nested.contentDocument!.body, 'Escape')

  expect(escape).toHaveBeenCalledOnce()
})

test('a shortcut ignoring repeats fires once while its key is held', () => {
  const toggle = on({ key: ['k'], alt: true, ignoreRepeat: true })

  document.body.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'k', altKey: true, bubbles: true })
  )
  press(document.body, 'k', { altKey: true, repeat: true })

  expect(toggle).toHaveBeenCalledOnce()
})

test('a shortcut fires on every repeat unless told otherwise', () => {
  const next = on({ key: ['ArrowDown'] })

  document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
  press(document.body, 'ArrowDown', { repeat: true })

  expect(next).toHaveBeenCalledTimes(2)
})

test('matches a shortcut by the key the browser reports', () => {
  const toggle = on({ key: [' '], ctrl: true })

  press(document.body, ' ', { ctrlKey: true, code: 'Space' })

  expect(toggle).toHaveBeenCalledOnce()
})

test('matches an unidentified key press by its physical key', () => {
  const toggle = on({ key: [' '], ctrl: true })

  press(document.body, 'Unidentified', { ctrlKey: true, code: 'Space' })

  expect(toggle).toHaveBeenCalledOnce()
})

test('altHeld follows Alt alone, not Ctrl+Alt', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true }))
  const held = shortcuts.altHeld.value
  window.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Control', altKey: true, ctrlKey: true })
  )
  const heldWithCtrl = shortcuts.altHeld.value
  window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Alt' }))

  expect([held, heldWithCtrl, shortcuts.altHeld.value]).toEqual([true, false, false])
})

test('altHeld is released when the window loses focus', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true }))
  window.dispatchEvent(new FocusEvent('blur'))

  expect(shortcuts.altHeld.value).toBe(false)
})

test('altHeld is released by a pointer move without Alt, e.g. after a missed Alt keyup', () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true }))
  window.dispatchEvent(new MouseEvent('pointermove', { altKey: true }))
  const heldWhileMovingWithAlt = shortcuts.altHeld.value
  window.dispatchEvent(new MouseEvent('pointermove'))

  expect([heldWhileMovingWithAlt, shortcuts.altHeld.value]).toEqual([true, false])
})

test('altHeld is released when a listened-to iframe loads a new document', async () => {
  const frame = element<HTMLIFrameElement>('<iframe></iframe>')
  await Promise.resolve()
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Alt', altKey: true }))
  frame.dispatchEvent(new Event('load'))

  expect(shortcuts.altHeld.value).toBe(false)
})
