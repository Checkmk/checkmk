<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Says where the links of a widget element lead, in a menu that opens on hover or keyboard
focus, with one link or several. A click on an element with several links, or Enter, Space or
ArrowDown on it, keeps the menu open until a click outside or Escape; with one link, the element
itself is the link. The slot is the element, which the caller renders and styles; without
entries, it shows alone. The menu is portalled, so it opens from inside SVG figures too.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { PopoverAnchor, PopoverContent, PopoverPortal, PopoverRoot } from 'reka-ui'
import { computed, nextTick, onBeforeUnmount, ref, useTemplateRef } from 'vue'

import { useSinglePopup } from '@/dashboard/composables/useSinglePopup'
import type { ContextualLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

import ContextualLinkEntryRow from './ContextualLinkEntryRow.vue'
import HtmlBoundary from './HtmlBoundary.vue'
import { byKeyboard as focusedByKeyboard } from './figures/lib/byKeyboard'

// Moving the pointer across a widget flashes no menus over the elements it passes.
const OPEN_DELAY_MS = 300
// Long enough to reach the menu diagonally.
const CLOSE_DELAY_MS = 350
const OPENING_KEYS = ['Enter', ' ', 'ArrowDown']

const props = defineProps<{
  entries: ContextualLinkEntry[]
  inSvg?: boolean
}>()

const open = defineModel<boolean>('open', { default: false })
// Opened by a click or a key, the menu ignores where the pointer and focus go.
const pinned = defineModel<boolean>('pinned', { default: false })

defineSlots<{
  default(): unknown
  /** Shown above the links, such as the data of the element. */
  header?(): unknown
}>()

const { _t } = usei18n()

const several = computed(() => props.entries.length > 1)
// Opened by a key, the menu takes keyboard focus and hands it back to the element.
const byKeyboard = ref(false)
const element = ref<Element | null>(null)

let timer: ReturnType<typeof setTimeout> | undefined
function after(delay: number, action: () => void): void {
  clearTimeout(timer)
  timer = setTimeout(action, delay)
}
function cancel(): void {
  clearTimeout(timer)
}
// Gone with its element, the menu has nothing to hand keyboard focus back to.
onBeforeUnmount(() => {
  cancel()
  byKeyboard.value = false
})

// Closing keeps `byKeyboard`, which tells where focus goes once the menu is gone.
function setOpen(value: boolean, keyboard = false): void {
  cancel()
  open.value = value
  if (value) {
    byKeyboard.value = keyboard
  } else {
    pinned.value = false
  }
}

const heading = useTemplateRef<HTMLElement>('heading')

// Closed for another popup, the menu leaves keyboard focus where that one put it.
useSinglePopup(open, () => {
  byKeyboard.value = false
  setOpen(false)
})

function enter(event: PointerEvent): void {
  element.value = event.currentTarget as Element
  // A tap has no hover: it follows the one link, or its click opens the menu of several.
  if (event.pointerType === 'touch') {
    return
  }
  if (open.value) {
    cancel()
  } else {
    after(OPEN_DELAY_MS, () => setOpen(true))
  }
}

function leave(): void {
  if (pinned.value) {
    cancel()
  } else {
    after(CLOSE_DELAY_MS, () => setOpen(false))
  }
}

// Focus handed back to the element as the menu closes opens it no second time.
let refocusing = false

function focus(event: FocusEvent): void {
  element.value = event.currentTarget as Element
  if (!refocusing && !open.value && focusedByKeyboard(event)) {
    after(OPEN_DELAY_MS, () => setOpen(true))
  }
}

// Focus moving into a link menu keeps this one, so a click on one of its links still lands.
function blur(event: FocusEvent): void {
  const into = event.relatedTarget
  if (!pinned.value && !(into instanceof Element && into.closest('.db-contextual-link-menu'))) {
    setOpen(false)
  }
}

async function pin(keyboard: boolean): Promise<void> {
  const wasOpen = open.value
  setOpen(true, keyboard)
  pinned.value = true
  // Opening the menu moves focus into it; a menu already open by hover or focus needs a hand.
  if (keyboard && wasOpen) {
    await nextTick()
    heading.value?.parentElement?.querySelector<HTMLElement>('a[href]')?.focus()
  }
}

function click(event: MouseEvent): void {
  if (several.value) {
    event.preventDefault()
    element.value = event.currentTarget as Element
    void pin(false)
  }
}

function keydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    cancel()
  } else if (several.value && OPENING_KEYS.includes(event.key)) {
    event.preventDefault()
    element.value = event.currentTarget as Element
    void pin(true)
  }
}

// A click on the element itself is handled by `click`, not as a click away. A click away keeps
// focus where it put it.
function interactOutside(event: Event): void {
  if (event.target instanceof Node && element.value?.contains(event.target)) {
    event.preventDefault()
  } else {
    byKeyboard.value = false
  }
}

function openAutoFocus(event: Event): void {
  if (!byKeyboard.value) {
    event.preventDefault()
  }
}

function closeAutoFocus(event: Event): void {
  event.preventDefault()
  const target = element.value
  if (byKeyboard.value && (target instanceof HTMLElement || target instanceof SVGElement)) {
    refocusing = true
    target.focus()
    refocusing = false
  }
}

function moveFocus(event: KeyboardEvent): void {
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key]
  if (step === undefined || !(event.currentTarget instanceof HTMLElement)) {
    return
  }
  event.preventDefault()
  const links = [...event.currentTarget.querySelectorAll<HTMLElement>('a[href]')]
  const index = links.indexOf(document.activeElement as HTMLElement)
  links[(index + step + links.length) % links.length]?.focus()
}
</script>

<template>
  <slot v-if="entries.length === 0" />
  <PopoverRoot v-else :open="open" :modal="false" @update:open="(value: boolean) => setOpen(value)">
    <PopoverAnchor
      as-child
      :aria-haspopup="several ? 'dialog' : undefined"
      :aria-expanded="several ? open : undefined"
      @pointerenter="enter"
      @pointerleave="leave"
      @focus="focus"
      @blur="blur"
      @click="click"
      @keydown="keydown"
    >
      <slot />
    </PopoverAnchor>
    <HtmlBoundary :in-svg="inSvg">
      <PopoverPortal>
        <PopoverContent
          class="cmk-vue-app db-contextual-link-menu"
          side="bottom"
          align="start"
          :side-offset="4"
          :aria-label="_t('Open')"
          @pointerenter="cancel"
          @pointerleave="leave"
          @interact-outside="interactOutside"
          @open-auto-focus="openAutoFocus"
          @close-auto-focus="closeAutoFocus"
          @keydown="moveFocus"
        >
          <template v-if="$slots.header">
            <div class="db-contextual-link-menu__header"><slot name="header" /></div>
            <hr class="db-contextual-link-menu__divider" />
          </template>
          <span ref="heading" class="db-contextual-link-menu__heading">{{ _t('Open') }}</span>
          <a
            v-for="(entry, index) in entries"
            :key="index"
            :href="entry.href"
            class="db-contextual-link-menu__item"
            @click="setOpen(false)"
          >
            <ContextualLinkEntryRow :entry="entry" />
          </a>
        </PopoverContent>
      </PopoverPortal>
    </HtmlBoundary>
  </PopoverRoot>
</template>

<style>
/* The menu is portalled out of this component, so its styles cannot be scoped. The graph's
   ContextualLinkChooser shares them. */
.db-contextual-link-menu {
  display: flex;
  z-index: var(--z-index-modal);
  flex-direction: column;
  box-sizing: border-box;
  min-width: 180px;
  max-width: 400px;
  max-height: max(200px, var(--reka-popper-available-height, 500px));
  padding: var(--dimension-2);
  overflow-y: auto;
  background: var(--ux-theme-1);
  border: 1px solid var(--ux-theme-6);
  border-radius: var(--border-radius);
  box-shadow: 0 2px 8px rgb(0 0 0 / 30%);
}

.db-contextual-link-menu__header {
  padding: var(--dimension-3) var(--dimension-4);
}

.db-contextual-link-menu__divider {
  width: 100%;
  margin: var(--dimension-2) 0;
  border: none;
  border-top: 1px solid var(--ux-theme-6);
}

.db-contextual-link-menu__heading {
  padding: var(--dimension-3) var(--dimension-4);
  color: var(--font-color-dimmed);
}

.db-contextual-link-menu__item {
  display: flex;
  align-items: center;
  min-height: var(--dimension-9);
  padding: var(--dimension-3) var(--dimension-4);
  color: inherit;
  text-decoration: none;
  border-radius: var(--border-radius);
  outline: none;
  cursor: pointer;

  &:is([data-highlighted], :hover, :focus-visible) {
    background-color: var(--ux-theme-3);
  }
}
</style>
