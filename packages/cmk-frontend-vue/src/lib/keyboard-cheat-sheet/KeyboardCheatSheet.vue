<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkHelpText from 'cmk-ui-library/components/CmkHelpText.vue'
import CmkIconButton from 'cmk-ui-library/components/CmkIconButton.vue'
import CmkKeyboardCombo from 'cmk-ui-library/components/CmkKeyboardCombo.vue'
import CmkPopup from 'cmk-ui-library/components/CmkPopup.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import {
  type KeyboardHelpEntry,
  type KeyboardHelpKind,
  getPageKeyboardHelp,
  subscribePageKeyboardHelp
} from 'cmk-ui-library/lib/keyboardHelp'
import { DialogTitle } from 'reka-ui'
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'

import { showCheatSheet, useCheatSheetVisible } from './cheatSheetKey'

const props = defineProps<{
  kinds: readonly KeyboardHelpKind[]
}>()

const { _t } = usei18n()

interface Row {
  kind: KeyboardHelpKind
  description: TranslatedString | undefined
  details: TranslatedString | undefined
  combos: string[][]
}

interface HintPart {
  key: string | undefined
  text: string
}

interface Group {
  scope: TranslatedString
  rows: Row[]
  hints: HintPart[][]
}

const firstScope = _t('Main menu')

const visible = useCheatSheetVisible()
const entries = ref<KeyboardHelpEntry[]>([])
const panel = useTemplateRef<HTMLElement>('panel')

function refresh(): void {
  if (visible.value) {
    entries.value = getPageKeyboardHelp()
  }
}

function close(): void {
  showCheatSheet(false)
}

function hintParts(hint: string): HintPart[] {
  return hint
    .split(/\[([^\]]+)\]/)
    .map(
      (part, index): HintPart =>
        index % 2 === 1 ? { key: part, text: '' } : { key: undefined, text: part }
    )
    .filter((part) => part.key !== undefined || part.text !== '')
}

function sameCombo(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((key, index) => key === b[index])
}

const groups = computed<Group[]>(() => {
  const wanted = new Set(props.kinds)
  const byScope = new Map<string, Group>()
  const rowsByKey = new Map<string, Row>()
  const hintsSeen = new Set<string>()
  for (const entry of entries.value) {
    if (!wanted.has(entry.kind)) {
      continue
    }
    let group = byScope.get(entry.scope)
    if (!group) {
      group = { scope: entry.scope, rows: [], hints: [] }
      byScope.set(entry.scope, group)
    }
    if (entry.kind === 'hint') {
      const hintKey = `${entry.scope}\n${entry.description ?? ''}`
      if (entry.description && !hintsSeen.has(hintKey)) {
        hintsSeen.add(hintKey)
        group.hints.push(hintParts(entry.description))
      }
      continue
    }
    const rowKey = [
      entry.scope,
      entry.kind,
      entry.description ?? `\0${entry.combo.join('+')}`
    ].join('\n')
    let row = rowsByKey.get(rowKey)
    if (!row) {
      row = { kind: entry.kind, description: entry.description, details: undefined, combos: [] }
      rowsByKey.set(rowKey, row)
      group.rows.push(row)
    }
    row.details ??= entry.details
    if (!row.combos.some((combo) => sameCombo(combo, entry.combo))) {
      row.combos.push([...entry.combo])
    }
  }
  for (const group of byScope.values()) {
    group.rows.sort((a, b) => Number(a.kind === 'widget') - Number(b.kind === 'widget'))
  }
  return [...byScope.values()].sort(
    (a, b) => Number(b.scope === firstScope) - Number(a.scope === firstScope)
  )
})

function rowsPerColumn(group: Group): number {
  return Math.max(1, Math.ceil(group.rows.length / 2))
}

let unsubscribe: (() => void) | null = null

watch(visible, (shown) => {
  if (shown) {
    refresh()
  }
})

watch(panel, (element) => element?.closest<HTMLElement>('[role="dialog"]')?.focus())

onMounted(() => {
  unsubscribe = subscribePageKeyboardHelp(refresh)
  refresh()
})

onBeforeUnmount(() => {
  unsubscribe?.()
})
</script>

<template>
  <CmkPopup :open="visible" @close="close">
    <div ref="panel" class="lib-keyboard-cheat-sheet">
      <header class="lib-keyboard-cheat-sheet__header">
        <DialogTitle as-child>
          <CmkHeading type="h3">{{ _t('Keyboard navigation') }}</CmkHeading>
        </DialogTitle>
        <CmkIconButton
          name="close"
          size="small"
          :title="_t('Close')"
          :aria-label="_t('Close')"
          @click="close"
        />
      </header>
      <div class="lib-keyboard-cheat-sheet__body">
        <section v-for="group in groups" :key="group.scope" class="lib-keyboard-cheat-sheet__group">
          <CmkHeading type="h4" class="lib-keyboard-cheat-sheet__scope">{{
            group.scope
          }}</CmkHeading>
          <ul
            v-if="group.rows.length > 0"
            class="lib-keyboard-cheat-sheet__rows"
            :style="{ gridTemplateRows: `repeat(${rowsPerColumn(group)}, auto)` }"
          >
            <li
              v-for="(row, rowIndex) in group.rows"
              :key="rowIndex"
              class="lib-keyboard-cheat-sheet__row"
              :class="{
                'lib-keyboard-cheat-sheet__row--undocumented': row.description === undefined
              }"
            >
              <CmkKeyboardCombo :combos="row.combos" class="lib-keyboard-cheat-sheet__combo" />
              <span class="lib-keyboard-cheat-sheet__description">
                {{ row.description ?? _t('undocumented') }}
                <CmkHelpText v-if="row.details" :help="row.details" use-portal />
              </span>
            </li>
          </ul>
          <p
            v-for="(hint, hintIndex) in group.hints"
            :key="hintIndex"
            class="lib-keyboard-cheat-sheet__hint"
          >
            <template v-for="(part, partIndex) in hint" :key="partIndex">
              <CmkKeyboardCombo v-if="part.key !== undefined" :combos="[[part.key]]" />
              <template v-else>{{ part.text }}</template>
            </template>
          </p>
        </section>
      </div>
      <footer class="lib-keyboard-cheat-sheet__footer">
        <CmkButton @click="close">{{ _t('Close') }}</CmkButton>
      </footer>
    </div>
  </CmkPopup>
</template>

<style scoped>
.lib-keyboard-cheat-sheet {
  --lib-keyboard-cheat-sheet-inset: calc(2 * var(--dimension-8));

  align-self: stretch;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  width: calc(600px - var(--lib-keyboard-cheat-sheet-inset));
  max-width: calc(100vw - var(--lib-keyboard-cheat-sheet-inset));
  min-height: calc(450px - var(--lib-keyboard-cheat-sheet-inset));
  max-height: calc(70vh - var(--lib-keyboard-cheat-sheet-inset));
}

.lib-keyboard-cheat-sheet__header {
  display: flex;
  flex: 0 0 auto;
  gap: var(--dimension-4);
  align-items: center;
  justify-content: space-between;
  padding-bottom: var(--dimension-5);
}

.lib-keyboard-cheat-sheet__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

.lib-keyboard-cheat-sheet__group + .lib-keyboard-cheat-sheet__group {
  margin-top: var(--dimension-6);
}

.lib-keyboard-cheat-sheet__scope {
  margin-bottom: var(--dimension-4);
}

.lib-keyboard-cheat-sheet__rows {
  display: grid;
  grid-auto-flow: column;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--dimension-4) var(--dimension-6);
  padding: 0;
  margin: 0;
  list-style: none;
}

.lib-keyboard-cheat-sheet__row {
  display: flex;
  gap: var(--dimension-4);
  align-items: center;
  min-width: 0;
}

.lib-keyboard-cheat-sheet__combo {
  flex: 0 0 auto;
}

.lib-keyboard-cheat-sheet__description {
  min-width: 0;
}

.lib-keyboard-cheat-sheet__row--undocumented .lib-keyboard-cheat-sheet__description {
  font-style: italic;
  color: var(--font-color-dimmed);
}

.lib-keyboard-cheat-sheet__hint {
  margin: var(--dimension-4) 0 0;
  color: var(--font-color-dimmed);
}

.lib-keyboard-cheat-sheet__footer {
  display: flex;
  flex: 0 0 auto;
  justify-content: flex-end;
  padding-top: var(--dimension-5);
}
</style>
