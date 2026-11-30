<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkIcon from 'cmk-ui-library/components/CmkIcon'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { computed, onBeforeUnmount, onMounted, ref, useId, useTemplateRef, watch } from 'vue'

import { useNavigation } from '@/maps/services/context'

/**
 * What the search found on a map that can step through it: how many, how many
 * of those it can bring into view, and which one it showed last.
 */
export interface SearchMatches {
  total: number
  reachable: number
  /** Zero-based; null until the operator steps to one. */
  current: number | null
}

const props = defineProps<{
  modelValue: string
  placeholder?: TranslatedString
  excludePrefixes?: readonly string[]
  // Embed in a normal toolbar flow instead of floating fixed top-right (used by
  // maps whose canvas fills 100%, e.g. the folder treemap, where a floating
  // overlay would cover data).
  inline?: boolean
  /** Set by a map that counts its matches and steps through them. */
  hits?: SearchMatches | undefined
}>()
const emit = defineEmits<{
  'update:modelValue': [string]
  step: [direction: 1 | -1]
}>()

const { _t, _tn } = usei18n()

const matchesText = computed(() => {
  const found = props.hits
  if (!found || !props.modelValue.trim()) {
    return null
  }
  if (found.total === 0) {
    return _t('No matches')
  }
  if (found.current !== null && found.reachable === found.total) {
    return _t('%{current} of %{total}', { current: found.current + 1, total: found.total })
  }
  return _tn('%{n} match', '%{n} matches', found.total, { n: found.total })
})

const matchesTitle = computed(() =>
  props.hits?.total === 0
    ? _t("Nothing on the map matches; type '/' for the search operators")
    : props.hits && props.hits.reachable < props.hits.total
      ? _t('Too many matches to show on the map; refine the search')
      : _t('Enter shows the next match, Shift+Enter the previous one')
)

function onEnter(event: KeyboardEvent): void {
  const picked = dropdownOpen.value ? operators.value[activeOperator.value] : undefined
  if (picked) {
    event.preventDefault()
    applyOperator(picked.prefix)
    return
  }
  if (!props.hits?.reachable || props.hits.reachable < props.hits.total) {
    return
  }
  event.preventDefault()
  emit('step', event.shiftKey ? -1 : 1)
}

const nav = useNavigation()

const operators = computed(() => {
  const all = [
    { prefix: 'h', label: _t('Host') },
    { prefix: 's', label: _t('Service') },
    { prefix: 'hg', label: _t('Host group') },
    { prefix: 'sg', label: _t('Service group') },
    { prefix: 'hl', label: _t('Host label') },
    { prefix: 'sl', label: _t('Service label') },
    { prefix: 'tg', label: _t('Host tag') },
    { prefix: 'id', label: _t('Object ID') }
  ]
  return all.filter((op) => !props.excludePrefixes?.includes(op.prefix))
})

/** A leading '/' calls up the operators; until one is picked, nothing is searched. */
function callsOperators(text: string): boolean {
  return text.trimStart().startsWith('/')
}

function searchOf(text: string): string {
  return callsOperators(text) ? '' : text
}

const typed = ref(props.modelValue)
watch(
  () => props.modelValue,
  (value) => {
    if (value !== searchOf(typed.value)) {
      typed.value = value
    }
  }
)

const local = computed({
  get: () => typed.value,
  set: (v: string) => {
    typed.value = v
    const search = searchOf(v)
    if (search !== props.modelValue) {
      emit('update:modelValue', search)
    }
  }
})

const rootRef = useTemplateRef<HTMLElement>('rootRef')
const inputRef = useTemplateRef<HTMLInputElement>('inputRef')
const dropdownOpen = ref(false)
/** The operator the arrow keys are on, or -1. */
const activeOperator = ref(-1)
const operatorListId = useId()
const operatorId = (index: number): string => `${operatorListId}-${index}`

function openDropdown() {
  dropdownOpen.value = true
}
function closeDropdown() {
  dropdownOpen.value = false
  activeOperator.value = -1
}

function moveOperator(event: KeyboardEvent, step: 1 | -1): void {
  if (!dropdownOpen.value) {
    return
  }
  event.preventDefault()
  const count = operators.value.length
  if (!count) {
    return
  }
  activeOperator.value = (activeOperator.value + step + count) % count
}
function toggleDropdown() {
  if (dropdownOpen.value) {
    closeDropdown()
  } else {
    openDropdown()
  }
  if (dropdownOpen.value) {
    inputRef.value?.focus()
  }
}
function openDropdownOnSlash() {
  if (callsOperators(inputRef.value?.value ?? '')) {
    openDropdown()
  }
}
function syncDropdownFromInput() {
  // Read the live DOM value: @input can fire before v-model has written it back.
  // Once the '/' is gone, the operators are not what the operator is typing.
  const text = inputRef.value?.value ?? ''
  if (callsOperators(text)) {
    openDropdown()
  } else if (text.trim()) {
    closeDropdown()
  }
}

function clearAll() {
  local.value = ''
  closeDropdown()
  inputRef.value?.focus()
}

function applyOperator(prefix: string) {
  const current = local.value
  const trimmed = current.trimStart()
  const leadingWs = current.slice(0, current.length - trimmed.length)
  if (callsOperators(trimmed)) {
    const rest = trimmed.slice(1).trimStart()
    local.value = `${leadingWs + prefix}:${rest}`
  } else if (trimmed.length === 0) {
    local.value = `${prefix}:`
  } else {
    local.value = `${current.replace(/\s+$/, '')} ${prefix}:`
  }
  closeDropdown()
  inputRef.value?.focus()
}

function onDocumentClick(event: MouseEvent) {
  if (!dropdownOpen.value) {
    return
  }
  if (!rootRef.value) {
    return
  }
  if (!rootRef.value.contains(event.target as Node)) {
    closeDropdown()
  }
}

onMounted(() => document.addEventListener('mousedown', onDocumentClick))
onBeforeUnmount(() => document.removeEventListener('mousedown', onDocumentClick))
</script>

<template>
  <div
    ref="rootRef"
    class="maps-map-search"
    :class="{
      'maps-map-search--open': dropdownOpen,
      'maps-map-search--inline': inline,
      'maps-map-search--kiosk': nav.state.kiosk && !inline
    }"
  >
    <CmkIcon name="search" size="small" class="maps-map-search__search-icon" />
    <input
      ref="inputRef"
      v-model="local"
      :placeholder="placeholder ?? _t('Search — type \'/\' for operators')"
      type="search"
      class="maps-map-search__input"
      role="combobox"
      aria-autocomplete="list"
      :aria-expanded="dropdownOpen"
      :aria-controls="dropdownOpen ? operatorListId : undefined"
      :aria-activedescendant="
        dropdownOpen && activeOperator >= 0 ? operatorId(activeOperator) : undefined
      "
      :aria-label="placeholder ?? _t('Search — type \'/\' for operators')"
      @focus="openDropdownOnSlash"
      @input="syncDropdownFromInput"
      @keydown.escape.stop="closeDropdown"
      @keydown.down="moveOperator($event, 1)"
      @keydown.up="moveOperator($event, -1)"
      @keydown.enter="onEnter"
    />
    <span
      v-if="matchesText"
      class="maps-map-search__matches"
      :class="{ 'maps-map-search__matches--none': hits?.total === 0 }"
      :title="matchesTitle"
      aria-live="polite"
      >{{ matchesText }}</span
    >
    <button
      v-if="local"
      type="button"
      class="maps-map-search__icon-btn"
      :title="_t('Clear search')"
      :aria-label="_t('Clear search')"
      @click="clearAll"
    >
      {{ untranslated('×') }}
    </button>
    <button
      type="button"
      class="maps-map-search__icon-btn maps-map-search__help"
      :class="{ 'maps-map-search__help--active': dropdownOpen }"
      :title="_t('Show search operators')"
      :aria-label="_t('Show search operators')"
      :aria-expanded="dropdownOpen"
      @click="toggleDropdown"
    >
      ?
    </button>
    <slot name="trailing" />

    <div v-if="dropdownOpen" class="maps-map-search__dropdown" @mousedown.prevent>
      <div :id="`${operatorListId}-title`" class="maps-map-search__dropdown-title">
        {{ _t('Search operators') }}
      </div>
      <ul
        :id="operatorListId"
        class="maps-map-search__operator-list"
        role="listbox"
        :aria-labelledby="`${operatorListId}-title`"
      >
        <li
          v-for="(op, index) in operators"
          :id="operatorId(index)"
          :key="op.prefix"
          role="option"
          class="maps-map-search__operator"
          :class="{ 'maps-map-search__operator--active': index === activeOperator }"
          :aria-selected="index === activeOperator"
          @click="applyOperator(op.prefix)"
        >
          <span class="maps-map-search__operator-tag">{{ op.prefix }}:</span>
          <span class="maps-map-search__operator-label">{{ op.label }}</span>
        </li>
      </ul>
      <div class="maps-map-search__info">
        <CmkIcon name="info-circle" size="small" class="maps-map-search__info-icon" />
        <span>{{
          _t(
            "Pick one here, or type '/' in the search box. Without a prefix all fields are searched; multiple terms must all match; '*' stands for any characters."
          )
        }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.maps-map-search {
  position: fixed;
  top: calc(36px + var(--dimension-5));
  right: var(--dimension-5);
  z-index: 6;
  display: flex;
  align-items: center;
  gap: var(--dimension-4);
  padding: var(--dimension-3) var(--dimension-4);
  border-radius: var(--border-radius);
  background: var(--maps-map-view-overlay-bg);
  border: 1px solid var(--default-border-color);
  min-width: 300px;
}

/* Full screen has no title bar to clear; the exit holds the corner, and the
   left one belongs to the zoom controls and the radar summary. */
.maps-map-search--kiosk {
  top: var(--dimension-5);
  right: calc(var(--dimension-5) + var(--dimension-9) + var(--dimension-4));
}

/* Embedded in a toolbar: sit in the normal flow, so it never
   covers map content. */
.maps-map-search--inline {
  position: relative;
  top: auto;
  right: auto;
  z-index: auto;
  min-width: 0;
  width: 260px;
  background: var(--ux-theme-1);
}

.maps-map-search__search-icon {
  flex-shrink: 0;
}

.maps-map-search__input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: none;
  color: var(--font-color);
  font-size: var(--font-size-normal);
}

.maps-map-search__input::placeholder {
  color: var(--font-color-dimmed);
}

/* We render our own clear button — hide the native one to avoid a duplicate "×". */
.maps-map-search__input::-webkit-search-cancel-button {
  display: none;
}

.maps-map-search__matches {
  flex-shrink: 0;
  color: var(--font-color-dimmed);
  font-size: var(--font-size-small);
  white-space: nowrap;
}

/* A search that finds nothing is the one count the operator must not miss. */
.maps-map-search__matches--none {
  color: var(--font-color);
  font-size: var(--font-size-normal);
}

.maps-map-search__icon-btn {
  background: transparent;
  border: none;
  color: var(--font-color-dimmed);
  cursor: pointer;
  font-size: var(--font-size-large);
  line-height: 1;
  padding: 0 var(--dimension-3);
  border-radius: var(--border-radius);
}

.maps-map-search__icon-btn:hover {
  color: var(--font-color);
  background: var(--input-hover-bg-color);
}

.maps-map-search__input:focus-visible,
.maps-map-search__icon-btn:focus-visible {
  outline: revert;
}

.maps-map-search__help {
  font-weight: var(--font-weight-bold);
  font-size: var(--font-size-normal);
}

.maps-map-search__help--active {
  color: var(--font-color);
  background: var(--input-hover-bg-color);
}

.maps-map-search__dropdown {
  position: absolute;
  top: calc(100% + 4px);
  left: 0;
  right: 0;
  z-index: 20;
  background: var(--ux-theme-1);
  border: 1px solid var(--default-border-color);
  border-radius: var(--border-radius);
  box-shadow: var(--maps-shadow-canvas-overlay-high);
  overflow: hidden;
}

.maps-map-search__dropdown-title {
  padding: var(--dimension-4) var(--dimension-5);
  font-size: var(--font-size-small);
  font-weight: var(--font-weight-bold);
  color: var(--font-color-dimmed);
  border-bottom: 1px solid var(--default-border-color);
}

.maps-map-search__operator-list {
  list-style: none;
  margin: 0;
  padding: var(--dimension-3) 0;
  max-height: 320px;
  overflow-y: auto;
}

.maps-map-search__operator {
  display: flex;
  align-items: center;
  gap: var(--dimension-5);
  padding: var(--dimension-4) var(--dimension-5);
  cursor: pointer;
  font-size: var(--font-size-normal);
  color: var(--font-color);
}

.maps-map-search__operator:hover,
.maps-map-search__operator--active {
  background: var(--input-hover-bg-color);
}

.maps-map-search__operator-tag {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 28px;
  padding: var(--dimension-1) var(--dimension-4);
  border: 1px solid var(--default-border-color);
  border-radius: var(--border-radius);
  font-family: var(--font-monospace, ui-monospace, monospace);
  font-size: var(--font-size-small);
  color: var(--font-color);
  background: var(--background-muted);
}

.maps-map-search__operator-label {
  color: var(--font-color);
}

.maps-map-search__info {
  display: flex;
  align-items: flex-start;
  gap: var(--dimension-4);
  padding: var(--dimension-4) var(--dimension-5);
  border-top: 1px solid var(--default-border-color);
  background: var(--background-muted);
  font-size: var(--font-size-normal);
  line-height: 1.4;
  color: var(--font-color-dimmed);
}

.maps-map-search__info-icon {
  flex-shrink: 0;
  margin-top: var(--dimension-1);
}
</style>
