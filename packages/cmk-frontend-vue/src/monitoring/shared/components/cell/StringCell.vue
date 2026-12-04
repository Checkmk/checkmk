<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed, ref } from 'vue'

import { spellStateMarkers } from '@/monitoring/shared/spellStateMarkers'

import PluginOutput from '../PluginOutput.vue'
import BaseCell, { type CellLink, type CellVerticalAlign } from './BaseCell.vue'

/** A text colour other than the regular one. */
export type StringCellTone = 'secondary' | 'error'

const props = withDefaults(
  defineProps<{
    value: string | undefined
    linkedTo?: CellLink | undefined
    columnId?: string | undefined
    emptyLabel?: string | undefined
    button?: boolean | undefined
    /** Opens what a click on its row opens. */
    main?: boolean | undefined
    verticalAlign?: CellVerticalAlign | undefined
    noWrap?: boolean | undefined
    titleOnlyWhenCut?: boolean | undefined
    /** Renders the state markers a check embeds in its output, for a cell showing one. */
    stateMarkers?: boolean | undefined
    tone?: StringCellTone | undefined
  }>(),
  { linkedTo: undefined }
)

const emit = defineEmits<{
  (event: 'click', payload: MouseEvent): void
}>()

const display = computed(() => props.value ?? props.emptyLabel ?? 'n/a')

const cut = ref(false)
const title = computed(() => {
  if (props.titleOnlyWhenCut && !cut.value) {
    return undefined
  }
  return props.stateMarkers && props.value ? spellStateMarkers(props.value) : props.value
})

function measureCut(event: MouseEvent): void {
  const text = event.currentTarget as HTMLElement
  cut.value = text.scrollWidth > text.clientWidth || text.scrollHeight > text.clientHeight
}
</script>

<template>
  <BaseCell
    class="monitoring-string-cell"
    :column-id="columnId"
    :linked-to="linkedTo"
    :button="button"
    :button-label="value === undefined ? undefined : untranslated(value)"
    :main="main"
    :vertical-align="verticalAlign"
    :no-wrap="noWrap"
    @click="emit('click', $event)"
  >
    <template #default>
      <span
        :title="title"
        class="monitoring-string-cell__text monitoring-base-cell__text"
        :class="{
          [`monitoring-string-cell__text--${tone}`]: tone !== undefined,
          'monitoring-string-cell__text--empty-string': display === 'n/a' || display === emptyLabel
        }"
        @mouseenter="titleOnlyWhenCut && measureCut($event)"
      >
        <PluginOutput v-if="stateMarkers && value" :output="value" />
        <template v-else>{{ display }}</template>
      </span>
    </template>
    <template v-if="$slots.aside" #aside>
      <slot name="aside" />
    </template>
  </BaseCell>
</template>

<style scoped>
.monitoring-string-cell__text {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: var(--monitoring-table-line-clamp, 3);
  line-clamp: var(--monitoring-table-line-clamp, 3);
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
  overflow: hidden;
  overflow-wrap: anywhere;

  &.monitoring-string-cell__text--secondary {
    color: var(--font-color-secondary);
  }

  &.monitoring-string-cell__text--error {
    color: var(--status-text-color-error-strong);
  }

  /* After the tones, so an empty value looks empty whatever its tone. */
  &.monitoring-string-cell__text--empty-string {
    font-style: italic;
    color: var(--font-color-dimmed);
  }
}

/* stylelint-disable selector-pseudo-class-no-unknown */
/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.monitoring-string-cell :deep(.monitoring-base-cell__highlight) {
  flex: 1 1 auto;
  min-width: 0;
}

/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.monitoring-string-cell :deep(.monitoring-base-cell__clickable) .monitoring-string-cell__text {
  width: auto;
  max-width: 100%;
}
</style>
