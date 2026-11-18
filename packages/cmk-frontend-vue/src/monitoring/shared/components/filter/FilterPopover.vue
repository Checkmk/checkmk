<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Generic popover shell for a column filter. It owns only shell concerns:
open/close, positioning, click-outside and keyboard navigation between the
focusable rows (via the shared KeyShortcutService). The default slot renders the
filter UI; it gets the draft, a function to update it and one to report whether
the draft can be applied.

Edits are staged in a `draft` that is snapshotted from the committed model when
the popover opens. The slot content binds to that draft, so toggling
options never touches the committed model directly. "Apply" commits the draft
(closing the popover and updating the table), and so do picking a sort
direction and pressing Enter in a text, number or date field; "Cancel", Escape
and click-outside discard the draft, leaving the model at the state it had on
open.
-->
<script setup lang="ts" generic="T">
import CmkButton from 'cmk-ui-library/components/CmkButton/CmkButton.vue'
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { getKeyShortcutServiceInstance } from 'cmk-ui-library/lib/keyShortcuts'
import { useWidgetKeys } from 'cmk-ui-library/lib/keyboardHelp'
import useClickOutside from 'cmk-ui-library/lib/useClickOutside'
import {
  provideFloatingBoundary,
  provideFloatingTarget
} from 'cmk-ui-library/lib/useFloatingTarget'
import useId from 'cmk-ui-library/lib/useId'
import { useResizeObserver } from 'cmk-ui-library/lib/useResizeObserver'
import { type CSSProperties, computed, nextTick, onBeforeUnmount, ref, shallowRef } from 'vue'

import type { SortDirection } from './types'

const props = defineProps<{
  /** Human-readable column name, used for the accessible popover label. */
  label: string
  clearLabel: string
  /** Title of the filter section, shown opposite the clear button. */
  heading: string | null
  /**
   * Selector of the ancestor the panel lines up with, resolved with `closest`.
   * Null, the panel lines up with the trigger itself.
   */
  anchor: string | null
  arrowNavigation: boolean
  /** Asked on Apply; false keeps the panel open, on the error the content has just revealed. */
  beforeApply: () => boolean
  /** Offer the column's sort directions above the filter. */
  sortable: boolean
  /**
   * Labels of the columns the table is already sorted by ahead of this one.
   * Non-empty, the panel also offers to extend that sort by this column.
   */
  extendsSortOf: string[]
}>()

const model = defineModel<T | undefined>({ required: true })

const sort = defineModel<SortDirection>('sort', { default: false })

const extendedSort = defineModel<SortDirection>('extendedSort', { default: false })

const emit = defineEmits<{
  /** The panel opened or closed. */
  openChange: [open: boolean]
}>()

defineSlots<{
  trigger(props: {
    toggle: () => void
    isOpen: boolean
    isActive: boolean
    panelId: string
  }): unknown
  default(props: {
    draft: T | undefined
    update: (value: T | undefined) => void
    setValid: (valid: boolean) => void
  }): unknown
}>()

const { _t } = usei18n()
useWidgetKeys(_t('Filter'), [{ combo: ['Alt', 'ArrowDown'], description: _t('Open filter') }])
const panelId = useId()

const vClickOutside = useClickOutside()
const shortcuts = getKeyShortcutServiceInstance()
let shortcutIds: string[] = []

const isOpen = ref(false)
const flipUp = ref(false)
const alignment = ref<CSSProperties>({})
// Height cap that keeps the whole panel, and with it the footer buttons, within the visible
// part of its scroll container. Taller content scrolls inside the panel instead.
const maxHeight = ref<number | undefined>(undefined)
// Swallow the click-outside fired by the same click that opened the popover.
const suppressNextClickOutside = ref(false)
// Whether the press behind the current click started within the funnel.
const pressStartedInside = ref(false)

// Staged edits, snapshotted from the committed model on open. Only Apply writes
// this back to the model; cancelling discards it.
const draft = shallowRef<T>()

// Bumped to force the slot content to re-initialise from the draft.
// The per-type filter components derive their internal display state from the
// model only at setup, so resetting the draft (Clear) needs a remount to take.
const draftKey = ref(0)

const isValid = ref(true)

const panel = ref<HTMLElement | null>(null)
const body = ref<HTMLElement | null>(null)
const trigger = ref<HTMLElement | null>(null)
const scrollArea = ref<HTMLElement | null>(null)
const scrollContent = ref<HTMLElement | null>(null)

// Whether the sort options and filter outgrow the capped panel and have to scroll. Scrolling only
// then leaves content a filter positions absolutely within the panel free to overflow it whenever
// the panel fits.
const overflowing = ref(false)

function updateOverflowing(): void {
  overflowing.value =
    scrollArea.value !== null &&
    scrollContent.value !== null &&
    scrollContent.value.offsetHeight > scrollArea.value.clientHeight
}

const { observe } = useResizeObserver(updateOverflowing)
observe(scrollArea)
observe(scrollContent)

// A filter component may mount floating content of its own (a CmkDropdown's
// suggestion list, say). Unless it lands inside the panel it teleports to the
// body, and then opening it reads as a click outside the panel and closes the
// whole funnel. Registering the panel as the floating target keeps that content
// within it, the way CmkSlideIn does for its own descendants.
provideFloatingTarget(() => panel.value ?? undefined)

// Floating content that is not portaled - the calendar of a date filter - stacks no higher than
// the panel, so the page around the table would cover any part of it reaching past the table.
// It keeps within the area the panel is capped to.
provideFloatingBoundary(() =>
  trigger.value ? (clippingAncestor(trigger.value) ?? undefined) : undefined
)

const isActive = computed(() => model.value !== undefined)

const sortOptions = computed<{ direction: SortDirection; label: string }[]>(() => [
  { direction: 'asc', label: _t('Sort ascending') },
  { direction: 'desc', label: _t('Sort descending') },
  { direction: false, label: _t('No sorting / default sorting') }
])

const extendSortOptions = computed<{ direction: SortDirection; label: string }[]>(() =>
  sortOptions.value.filter((option) => option.direction !== false)
)

const canExtendSort = computed(() => props.extendsSortOf.length > 0)

const extendSortHeading = computed(() =>
  _t('Extend active sorting of %{columns} by', {
    columns: props.extendsSortOf.map((label) => `"${label}"`).join(', ')
  })
)

const sortHeadingId = useId()
const extendSortHeadingId = useId()

function isSortMarked(direction: SortDirection): boolean {
  return direction === false
    ? sort.value === false && extendedSort.value === false
    : sort.value === direction
}

const panelStyle = computed<CSSProperties>(() => ({
  ...alignment.value,
  ...(maxHeight.value === undefined ? {} : { maxHeight: `${maxHeight.value}px` })
}))

function update(value: T | undefined): void {
  draft.value = value
}

function setValid(valid: boolean): void {
  isValid.value = valid
}

function open(): void {
  if (isOpen.value) {
    return
  }
  draft.value = model.value
  isValid.value = true
  // Measure the panel at its natural height, not at the cap of its previous opening.
  maxHeight.value = undefined
  isOpen.value = true
  emit('openChange', true)
  suppressNextClickOutside.value = true
  setTimeout(() => {
    suppressNextClickOutside.value = false
  }, 0)
  registerShortcuts()
  // Capture, so it still runs when the floating content stops propagation.
  document.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('resize', onWindowResize)
  void nextTick(() => {
    positionPanel()
    focusFilter()
  })
}

// A resized or zoomed window changes the room the panel has, so fit it again from its natural
// height.
function onWindowResize(): void {
  maxHeight.value = undefined
  void nextTick(positionPanel)
}

function close(): void {
  if (!isOpen.value) {
    return
  }
  isOpen.value = false
  emit('openChange', false)
  removeShortcuts()
  document.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', onWindowResize)
  pressStartedInside.value = false
  trigger.value?.querySelector('button')?.focus()
}

function toggle(): void {
  if (isOpen.value) {
    close()
  } else {
    open()
  }
}

/** Alt+ArrowDown on the trigger opens the panel, like any dropdown; inside it the rows own the arrows. */
function onTriggerKeydown(event: KeyboardEvent): void {
  if (
    event.key !== 'ArrowDown' ||
    isOpen.value ||
    event.ctrlKey ||
    !event.altKey ||
    event.metaKey ||
    event.shiftKey
  ) {
    return
  }
  event.preventDefault()
  open()
}

function apply(): void {
  if (!isValid.value) {
    return
  }
  if (!props.beforeApply()) {
    return
  }
  model.value = draft.value
  close()
}

function pickSort(direction: SortDirection): void {
  sort.value = direction
  apply()
}

function pickExtendedSort(direction: SortDirection): void {
  extendedSort.value = direction
  apply()
}

function cancel(): void {
  close()
}

function clear(): void {
  draft.value = undefined
  isValid.value = true
  draftKey.value += 1
  // The remount replaces the field the user was typing in, and the click has
  // moved focus to the Clear button, so hand it back to the fresh filter.
  void nextTick(focusFilter)
}

// Enter in a typed-in field applies, as in any form. Search fields are left
// out: they narrow a list of options or suggestions, so Enter there belongs to
// that search. So are keys a control has already claimed, and the Enter that
// confirms an IME candidate (Safari reports it as keyCode 229, not composing).
const TEXT_INPUT_TYPES = new Set([
  'text',
  'number',
  'email',
  'url',
  'tel',
  'password',
  'date',
  'time',
  'datetime-local'
])

function onBodyEnter(event: KeyboardEvent): void {
  const target = event.target
  if (
    event.defaultPrevented ||
    event.isComposing ||
    event.keyCode === 229 ||
    !(target instanceof HTMLInputElement) ||
    !TEXT_INPUT_TYPES.has(target.type)
  ) {
    return
  }
  event.preventDefault()
  apply()
}

// Floating content inside the panel typically unmounts on the very click that
// activates it - picking a dropdown option, say. The click-outside check runs
// after that, on a target already detached from the document, so it no longer
// tests as "inside" and the funnel would close along with it. Pointerdown fires
// while the target is still mounted, so that is where "inside" is decided.
function onPointerDown(event: PointerEvent): void {
  const target = event.target as Node | null
  pressStartedInside.value =
    target !== null &&
    (panel.value?.contains(target) === true || trigger.value?.contains(target) === true)
}

function onClickOutside(): void {
  if (suppressNextClickOutside.value || pressStartedInside.value) {
    return
  }
  close()
}

// Gap kept between the panel and the edge of the area it is confined to.
const EDGE_MARGIN_PX = 8

function positionPanel(): void {
  const panelEl = panel.value
  const triggerEl = trigger.value
  if (!panelEl || !triggerEl) {
    return
  }
  const triggerRect = triggerEl.getBoundingClientRect()
  const clipping = clippingBounds(triggerEl)
  // The panel moves along with its trigger, which may sit in a sticky table header: scrolling
  // never reveals a part that sticks out of the visible area, so it has to fit within it.
  const visibleTop = Math.max(clipping.top, 0)
  const visibleBottom = Math.min(clipping.bottom, window.innerHeight)
  const spaceBelow = visibleBottom - triggerRect.bottom - EDGE_MARGIN_PX
  const spaceAbove = triggerRect.top - visibleTop - EDGE_MARGIN_PX
  flipUp.value = spaceBelow < panelEl.offsetHeight && spaceAbove > spaceBelow
  maxHeight.value = Math.max(flipUp.value ? spaceAbove : spaceBelow, 0)
  void nextTick(updateOverflowing)

  const anchorRect = anchorElement(triggerEl).getBoundingClientRect()
  const alignLeft = Math.max(anchorRect.left, clipping.left)
  const alignRight = Math.min(anchorRect.right, clipping.right)
  const overflowsRight = alignLeft + panelEl.offsetWidth > clipping.right
  const fitsLeftwards = alignRight - clipping.left >= panelEl.offsetWidth
  alignment.value =
    overflowsRight && fitsLeftwards
      ? { left: 'auto', right: `${triggerRect.right - alignRight}px` }
      : { left: `${alignLeft - triggerRect.left}px`, right: 'auto' }
}

function anchorElement(el: HTMLElement): HTMLElement {
  return props.anchor === null ? el : (el.closest<HTMLElement>(props.anchor) ?? el)
}

interface Bounds {
  top: number
  bottom: number
  left: number
  right: number
}

/**
 * Visible area of the nearest ancestor that clips its overflow, or the viewport. That is the
 * ancestor's client box: its borders and scrollbars are no room for the panel.
 */
function clippingBounds(el: HTMLElement): Bounds {
  const node = clippingAncestor(el)
  if (!node) {
    return { top: 0, bottom: window.innerHeight, left: 0, right: window.innerWidth }
  }
  const rect = node.getBoundingClientRect()
  const top = rect.top + node.clientTop
  const left = rect.left + node.clientLeft
  return { top, bottom: top + node.clientHeight, left, right: left + node.clientWidth }
}

/** Nearest ancestor that clips its overflow. */
function clippingAncestor(el: HTMLElement): HTMLElement | null {
  let node: HTMLElement | null = el.parentElement
  while (node) {
    const { overflowX, overflowY } = getComputedStyle(node)
    if (clipsOverflow(overflowX) || clipsOverflow(overflowY)) {
      return node
    }
    node = node.parentElement
  }
  return null
}

function clipsOverflow(overflow: string): boolean {
  return overflow === 'auto' || overflow === 'scroll' || overflow === 'hidden'
}

// The focusable rows are whatever the slot content renders (search
// field, checkbox buttons, ...). Querying them keeps navigation type-agnostic.
function focusables(): HTMLElement[] {
  if (!panel.value) {
    return []
  }
  return Array.from(panel.value.querySelectorAll<HTMLElement>('input, button'))
}

function focusRow(index: number): void {
  const items = focusables()
  if (items.length === 0) {
    return
  }
  const clamped = Math.min(items.length - 1, Math.max(0, index))
  items[clamped]?.focus()
}

function focusFilter(): void {
  const first = body.value?.querySelector<HTMLElement>('input, button')
  if (first) {
    first.focus()
  } else {
    focusRow(0)
  }
}

function moveFocus(delta: number): void {
  const items = focusables()
  if (items.length === 0) {
    return
  }
  const current = items.indexOf(document.activeElement as HTMLElement)
  if (current < 0) {
    focusRow(delta > 0 ? 0 : items.length - 1)
    return
  }
  focusRow(current + delta)
}

function registerShortcuts(): void {
  if (shortcutIds.length > 0) {
    return
  }
  const scope = _t('Filter')
  shortcutIds = [shortcuts.on({ key: ['Escape'], scope, description: _t('Close filter') }, close)]
  if (props.arrowNavigation) {
    shortcutIds.push(
      shortcuts.on(
        { key: ['ArrowDown'], preventDefault: true, scope, description: _t('Next row') },
        () => moveFocus(1)
      ),
      shortcuts.on(
        { key: ['ArrowUp'], preventDefault: true, scope, description: _t('Previous row') },
        () => moveFocus(-1)
      )
    )
  }
}

function removeShortcuts(): void {
  if (shortcutIds.length > 0) {
    shortcuts.remove(shortcutIds)
    shortcutIds = []
  }
}

// Closing on Tab-out: only when focus genuinely leaves the panel for another
// element (relatedTarget is null for internal clicks on non-focusable area).
// Focus moving to the trigger is left to the trigger's own click handler, so a
// click on the trigger toggles closed instead of close-then-reopen.
function onFocusOut(event: FocusEvent): void {
  const next = event.relatedTarget as Node | null
  if (next && trigger.value?.contains(next)) {
    return
  }
  if (next && panel.value && !panel.value.contains(next)) {
    close()
  }
}

onBeforeUnmount(() => {
  if (isOpen.value) {
    emit('openChange', false)
  }
  removeShortcuts()
  document.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', onWindowResize)
})
</script>

<template>
  <span ref="trigger" class="monitoring-filter-popover" @keydown="onTriggerKeydown">
    <slot
      name="trigger"
      :toggle="toggle"
      :is-open="isOpen"
      :is-active="isActive"
      :panel-id="panelId"
    />

    <div
      v-if="isOpen"
      :id="panelId"
      ref="panel"
      v-click-outside="{ open: true, close: onClickOutside }"
      class="monitoring-filter-popover__panel"
      :class="{ 'monitoring-filter-popover__panel--up': flipUp }"
      :style="panelStyle"
      role="group"
      :aria-label="`Filter ${label}`"
      @focusout="onFocusOut"
    >
      <div
        ref="scrollArea"
        class="monitoring-filter-popover__scroll"
        :class="{ 'monitoring-filter-popover__scroll--overflowing': overflowing }"
      >
        <div ref="scrollContent">
          <div v-if="sortable" class="monitoring-filter-popover__sort">
            <div
              class="monitoring-filter-popover__sort-group"
              role="group"
              :aria-labelledby="sortHeadingId"
            >
              <span :id="sortHeadingId" class="monitoring-filter-popover__sort-heading">{{
                _t('Sort by this column')
              }}</span>
              <button
                v-for="option in sortOptions"
                :key="String(option.direction)"
                type="button"
                class="monitoring-filter-popover__sort-option"
                :aria-pressed="isSortMarked(option.direction)"
                @click="pickSort(option.direction)"
              >
                <CmkMultitoneIcon
                  v-if="option.direction !== false"
                  name="arrow-down"
                  :rotate="option.direction === 'asc' ? 180 : 0"
                  primary-color="font"
                  aria-hidden="true"
                  size="xsmall"
                />
                <span
                  v-else
                  class="monitoring-filter-popover__sort-option-spacer"
                  aria-hidden="true"
                ></span>
                {{ option.label }}
                <span
                  v-if="isSortMarked(option.direction)"
                  class="monitoring-filter-popover__sort-marker"
                  aria-hidden="true"
                ></span>
              </button>
            </div>
            <div
              v-if="canExtendSort"
              class="monitoring-filter-popover__sort-group"
              role="group"
              :aria-labelledby="extendSortHeadingId"
            >
              <span :id="extendSortHeadingId" class="monitoring-filter-popover__sort-heading">{{
                extendSortHeading
              }}</span>
              <button
                v-for="option in extendSortOptions"
                :key="String(option.direction)"
                type="button"
                class="monitoring-filter-popover__sort-option"
                :aria-pressed="extendedSort === option.direction"
                @click="pickExtendedSort(option.direction)"
              >
                <CmkMultitoneIcon
                  name="arrow-down"
                  :rotate="option.direction === 'asc' ? 180 : 0"
                  primary-color="font"
                  aria-hidden="true"
                  size="xsmall"
                />
                {{ option.label }}
                <span
                  v-if="extendedSort === option.direction"
                  class="monitoring-filter-popover__sort-marker"
                  aria-hidden="true"
                ></span>
              </button>
            </div>
          </div>

          <div class="monitoring-filter-popover__content">
            <div class="monitoring-filter-popover__content-header">
              <span v-if="heading !== null" class="monitoring-filter-popover__heading">{{
                heading
              }}</span>
              <CmkButton
                variant="text"
                size="small"
                class="monitoring-filter-popover__clear"
                @click="clear"
              >
                {{ clearLabel }}
              </CmkButton>
            </div>

            <div ref="body" @keydown.enter="onBodyEnter">
              <div :key="draftKey">
                <slot :draft="draft" :update="update" :set-valid="setValid" />
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="monitoring-filter-popover__footer">
        <CmkButton variant="primary" size="small" :disabled="!isValid" @click="apply">{{
          _t('Apply')
        }}</CmkButton>
        <CmkButton size="small" @click="cancel">{{ _t('Cancel') }}</CmkButton>
      </div>
    </div>
  </span>
</template>

<style scoped>
.monitoring-filter-popover {
  position: relative;
  display: inline-flex;
  height: 100%;
}

.monitoring-filter-popover__panel {
  position: absolute;
  top: 100%;
  left: 0;
  z-index: var(--z-index-dropdown-offset, 100);
  box-sizing: border-box;
  width: max-content;
  min-width: 330px;
  max-width: min(90vw, 32rem);
  background: var(--ux-theme-1);
  border: 1px solid var(--ux-theme-4);
  border-radius: var(--border-radius);
  box-shadow: 0 4px 12px rgb(0 0 0 / 25%);
  font-weight: var(--font-weight-default);
  text-align: left;
  white-space: normal;
  display: flex;
  flex-direction: column;
}

/* Sort options and filter scroll, so the footer buttons stay in reach on a short screen. */
.monitoring-filter-popover__scroll {
  flex: 1 1 auto;
  min-height: 0;
}

.monitoring-filter-popover__scroll--overflowing {
  overflow-y: auto;
}

.monitoring-filter-popover__sort {
  display: flex;
  flex-direction: column;
  padding: var(--dimension-3) 0;
  border-bottom: 1px solid var(--ux-theme-4);
}

.monitoring-filter-popover__sort-group {
  display: flex;
  flex-direction: column;
}

.monitoring-filter-popover__sort-heading {
  padding: var(--dimension-3) var(--dimension-5);
  font-weight: var(--font-weight-bold);
}

.monitoring-filter-popover__sort-option {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--dimension-5);
  padding: var(--dimension-3) var(--dimension-5);
  background: transparent;
  border: none;
  margin: 0;
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
  border-radius: 0;
  line-height: 20px;

  &:hover {
    background-color: var(--ux-theme-3);
  }
}

.monitoring-filter-popover__sort-option-spacer {
  width: 10px;
}

.monitoring-filter-popover__sort-marker {
  width: var(--dimension-3);
  height: var(--dimension-3);
  margin-left: auto;
  border-radius: 50%;
  background: var(--success);
}

.monitoring-filter-popover__content {
  width: 100%;
}

.monitoring-filter-popover__content-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--dimension-4);
  padding: var(--dimension-4) var(--dimension-5);
}

.monitoring-filter-popover__heading {
  font-weight: var(--font-weight-bold);
}

.monitoring-filter-popover__panel--up {
  top: auto;
  bottom: 100%;
  margin-top: 0;
  margin-bottom: var(--dimension-2);
}

.monitoring-filter-popover__footer {
  display: flex;
  gap: var(--dimension-4);
  justify-content: flex-end;
  padding: var(--dimension-4) var(--dimension-5);
  align-items: center;
  flex-shrink: 0;
  border-top: 1px solid var(--ux-theme-4);
}
</style>
