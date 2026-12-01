/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Type to focus (CMK-38372).
 *
 * Idle, a printable key nothing else binds starts a search: the first clickable element in
 * `scope` whose text contains the buffer gets the focus. Searching, the buffer owns the
 * keyboard: every printable key is typed into it, `/` and Space included, Down/Right/Tab
 * and Up/Left/Shift+Tab move between the matches, Backspace edits, the page's own
 * shortcuts stay quiet and the browser's keys pass. A search is abandoned by a pointer going
 * down anywhere, and the focus ring goes with it. It is finished by Esc, by Enter or a click
 * activating the match, or by the focus leaving the view; the focus then stays where it
 * landed. All matches are framed while searching. A text field is matched by its label or
 * placeholder, but only framed, not focused, so it doesn't take the keys meant for the
 * buffer; Enter focuses it.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import { getKeyboardHelp, useKeyboardHints } from 'cmk-ui-library/lib/keyboardHelp'
import { type Ref, onBeforeUnmount, onMounted, readonly, ref } from 'vue'

import { CHEAT_SHEET_COMBO } from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

import { INTERACTIVE_SELECTOR } from './interactiveSelector'
import { isTextEntry } from './isTextEntry'
import { viewsHelpScope } from './keyboardHints'

/** Framed by `TypeToFocusIndicator.vue`; the focused one keeps the ordinary focus ring. */
export const MATCH_ATTRIBUTE = 'data-type-to-focus-match'
/** The match the search is on: focused, unless it is a text field. */
export const CURRENT_ATTRIBUTE = 'data-type-to-focus-current'
const TEXT_FIELD_SELECTOR = 'input:not(:disabled):not([type="hidden"]), textarea:not(:disabled)'
const STEPS: Readonly<Record<string, -1 | 1>> = {
  ArrowDown: 1,
  ArrowRight: 1,
  Tab: 1,
  ArrowUp: -1,
  ArrowLeft: -1
}

export interface TypeToFocus {
  buffer: Readonly<Ref<string>>
  /** -1 while nothing matches. */
  index: Readonly<Ref<number>>
  count: Readonly<Ref<number>>
}

function normalise(text: string | null | undefined): string {
  return (text ?? '').replace(/\s+/g, ' ').trim().toLowerCase()
}

/** A tooltip only names an element without text; else it is prose, e.g. "…problem state". */
function labelOf(element: HTMLElement, text: string): string {
  return normalise(
    [
      ...Array.from((element as HTMLInputElement).labels ?? [], (label) => label.textContent),
      element.getAttribute('aria-label'),
      element.getAttribute('placeholder'),
      text ? '' : element.title
    ].join(' ')
  )
}

/** Visible-text matches first, label-only matches second, each in DOM order. */
function findMatches(scope: HTMLElement, needle: string): HTMLElement[] {
  const hidden = new Map<HTMLElement, boolean>()
  const isHidden = (node: HTMLElement): boolean => {
    let value = hidden.get(node)
    if (value === undefined) {
      value = window.getComputedStyle(node).display === 'none'
      hidden.set(node, value)
    }
    return value
  }
  const isVisible = (element: HTMLElement): boolean => {
    if (
      element.closest('[aria-hidden="true"]') ||
      window.getComputedStyle(element).visibility === 'hidden'
    ) {
      return false
    }
    for (
      let node: HTMLElement | null = element;
      node && node !== scope;
      node = node.parentElement
    ) {
      if (isHidden(node)) {
        return false
      }
    }
    return true
  }

  const byText: HTMLElement[] = []
  const byLabel: HTMLElement[] = []
  for (const element of scope.querySelectorAll<HTMLElement>(
    `${INTERACTIVE_SELECTOR}, ${TEXT_FIELD_SELECTOR}`
  )) {
    if (!isVisible(element)) {
      continue
    }
    const text = normalise(element.textContent)
    if (text.includes(needle)) {
      byText.push(element)
    } else if (labelOf(element, text).includes(needle)) {
      byLabel.push(element)
    }
  }
  return byText.concat(byLabel)
}

function stepOf(event: KeyboardEvent): -1 | 1 | undefined {
  return event.key === 'Tab' && event.shiftKey ? -1 : STEPS[event.key]
}

/** The combination as the help registry lists it, lower-cased: modifiers first, then the key. */
function comboOf(event: KeyboardEvent): string[] {
  const combo: string[] = []
  if (event.ctrlKey) {
    combo.push('ctrl')
  }
  if (event.shiftKey) {
    combo.push('shift')
  }
  if (event.altKey) {
    combo.push('alt')
  }
  combo.push(event.key.toLowerCase())
  return combo
}

function sameCombo(registered: readonly string[], combo: string[]): boolean {
  return (
    registered.length === combo.length &&
    registered.every((key, position) => key.toLowerCase() === combo[position])
  )
}

function isRegistered(combo: string[], kinds: readonly string[]): boolean {
  return getKeyboardHelp().some(
    (entry) => kinds.includes(entry.kind) && sameCombo(entry.combo, combo)
  )
}

/** Bound on its own by a page shortcut or a widget, like `/`; must not start a search. */
function isBoundKey(key: string): boolean {
  return isRegistered([key.toLowerCase()], ['shortcut', 'widget'])
}

/** A page shortcut with modifiers, like Alt+M. */
function isPageShortcut(event: KeyboardEvent): boolean {
  const combo = comboOf(event)
  return isRegistered(combo, ['shortcut']) && !sameCombo(CHEAT_SHEET_COMBO, combo)
}

/** Ours alone: nothing else on the page gets to see this key. */
function claim(event: KeyboardEvent): void {
  event.preventDefault()
  event.stopImmediatePropagation()
}

export function useTypeToFocus(scope: Readonly<Ref<HTMLElement | null>>): TypeToFocus {
  const { _t } = usei18n()
  useKeyboardHints(viewsHelpScope(), [
    _t(
      'Type letters to focus the first clickable text or field containing them, [Enter] to activate it, [Escape] to stop searching.'
    )
  ])

  const buffer = ref('')
  const index = ref(-1)
  const count = ref(0)
  let match: HTMLElement | null = null
  let marked: HTMLElement[] = []

  function mark(matches: HTMLElement[]): void {
    for (const element of marked) {
      element.removeAttribute(MATCH_ATTRIBUTE)
    }
    for (const element of matches) {
      element.setAttribute(MATCH_ATTRIBUTE, '')
    }
    marked = matches
  }

  function select(next: HTMLElement | null): void {
    match?.removeAttribute(CURRENT_ATTRIBUTE)
    next?.setAttribute(CURRENT_ATTRIBUTE, '')
    match = next
  }

  function reset(): void {
    mark([])
    select(null)
    buffer.value = ''
    index.value = -1
    count.value = 0
  }

  /** Abandoned: the focus ring goes too. */
  function abort(): void {
    if (match && document.activeElement === match) {
      match.blur()
    }
    reset()
  }

  /** Fulfilled, or something else took over: the focus stays where it is. */
  function finish(): void {
    reset()
  }

  /** `step` 0 restarts at the first match; the matches are re-read, rows come and go. */
  function jump(step: -1 | 0 | 1): void {
    const matches = scope.value ? findMatches(scope.value, buffer.value.toLowerCase()) : []
    count.value = matches.length
    mark(matches)
    if (matches.length === 0) {
      index.value = -1
      select(null)
      return
    }
    const position = match ? matches.indexOf(match) : -1
    index.value =
      step === 0 || position < 0 ? 0 : (position + step + matches.length) % matches.length
    select(matches[index.value] ?? null)
    match?.scrollIntoView({ block: 'nearest' })
    if (match && isTextEntry(match)) {
      ;(document.activeElement as HTMLElement | null)?.blur()
    } else {
      match?.focus({ preventScroll: true })
    }
  }

  /** Idle: only an unbound printable key starts a search, everything else keeps its meaning. */
  function onIdleKey(event: KeyboardEvent): void {
    if (event.ctrlKey || event.altKey || event.metaKey || event.repeat) {
      return
    }
    if (event.key.length !== 1 || event.key === ' ' || isBoundKey(event.key)) {
      return
    }
    claim(event)
    buffer.value = event.key
    jump(0)
  }

  /** Searching: the buffer owns the keyboard. */
  function onSearchKey(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      claim(event)
      finish()
      return
    }
    if (event.key === 'Enter' && !match) {
      claim(event)
      return
    }
    if (event.key === 'Enter' && match && isTextEntry(match)) {
      claim(event)
      const field = match
      finish()
      field.focus()
      return
    }
    if (event.key === 'Enter') {
      finish()
      return
    }
    if (event.ctrlKey || event.altKey || event.metaKey) {
      if (isPageShortcut(event)) {
        claim(event)
      }
      return
    }
    const step = stepOf(event)
    if (step) {
      claim(event)
      jump(step)
      return
    }
    if (event.key === 'Backspace') {
      claim(event)
      buffer.value = buffer.value.slice(0, -1)
      if (buffer.value) {
        jump(0)
      } else {
        abort()
      }
      return
    }
    if (event.key.length === 1) {
      claim(event)
      if (!event.repeat) {
        buffer.value += event.key
        jump(0)
      }
    }
  }

  function onKeyDown(event: KeyboardEvent): void {
    if (event.isComposing || isTextEntry(event.target)) {
      return
    }
    const active = document.activeElement
    if (active && active !== document.body && !scope.value?.contains(active)) {
      return
    }
    if (buffer.value) {
      onSearchKey(event)
    } else {
      onIdleKey(event)
    }
  }

  /** Space would still click the match on the way up. */
  function onKeyUp(event: KeyboardEvent): void {
    if (buffer.value && event.key === ' ' && !isTextEntry(event.target)) {
      claim(event)
    }
  }

  function onPointerDown(): void {
    abort()
  }

  /** Assistive technology activates a match with a click alone, no key or pointer event. */
  function onClick(): void {
    finish()
  }

  /** E.g. into a slide-in the match has opened. */
  function onFocusIn(event: FocusEvent): void {
    if (buffer.value && event.target instanceof Node && !scope.value?.contains(event.target)) {
      finish()
    }
  }

  onMounted(() => {
    window.addEventListener('keydown', onKeyDown, true)
    window.addEventListener('keyup', onKeyUp, true)
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('click', onClick, true)
    document.addEventListener('focusin', onFocusIn)
  })

  onBeforeUnmount(() => {
    reset()
    window.removeEventListener('keydown', onKeyDown, true)
    window.removeEventListener('keyup', onKeyUp, true)
    document.removeEventListener('pointerdown', onPointerDown, true)
    document.removeEventListener('click', onClick, true)
    document.removeEventListener('focusin', onFocusIn)
  })

  return { buffer: readonly(buffer), index: readonly(index), count: readonly(count) }
}
