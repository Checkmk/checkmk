<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Column filter of a monitoring table: a FilterPopover whose content is mounted
from a per-type registry. Each filter component owns its own state and
communicates via v-model (a `ColumnFilterValue` or undefined). New filter types
(numeric range, IP range, ...) register in FILTER_COMPONENTS without touching
the popover.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { type Component, inject, ref } from 'vue'

import type { FilterField } from '@/monitoring/shared/api/types'

import { MONITORING_SERVICE } from '../MonitoringTableContext'
import FilterAutocompleteChoice from './FilterAutocompleteChoice.vue'
import FilterBooleanGroup from './FilterBooleanGroup.vue'
import FilterCheckboxList from './FilterCheckboxList.vue'
import FilterCheckboxListWithFlags from './FilterCheckboxListWithFlags.vue'
import FilterColumnVisibility from './FilterColumnVisibility.vue'
import FilterDateTimeRange from './FilterDateTimeRange.vue'
import FilterDuration from './FilterDuration.vue'
import FilterNumeric from './FilterNumeric.vue'
import FilterPopover from './FilterPopover.vue'
import FilterStringInput from './FilterStringInput.vue'
import FilterStringInputWithCheckboxList from './FilterStringInputWithCheckboxList.vue'
import FilterVisualFilter from './FilterVisualFilter.vue'
import type { ColumnFilterDefinition, ColumnFilterValue, SortDirection } from './types'

const FILTER_COMPONENTS: Record<ColumnFilterDefinition['type'], Component> = {
  'checkbox-list': FilterCheckboxList,
  'checkbox-list-with-flags': FilterCheckboxListWithFlags,
  'string-input': FilterStringInput,
  'string-input-with-checkbox-list': FilterStringInputWithCheckboxList,
  numeric: FilterNumeric,
  'date-time-range': FilterDateTimeRange,
  duration: FilterDuration,
  'boolean-group': FilterBooleanGroup,
  'autocomplete-choice': FilterAutocompleteChoice,
  'column-visibility': FilterColumnVisibility,
  'visual-filter': FilterVisualFilter
}

// Filter types whose input owns the vertical arrow keys: numeric and date-time
// fields use them for native increment/decrement, so the dropdown must not
// hijack ArrowUp/ArrowDown for row navigation there.
const ARROW_NAV_DISABLED_TYPES = new Set<ColumnFilterDefinition['type']>([
  'numeric',
  'date-time-range',
  'duration'
])

defineProps<{
  definition: ColumnFilterDefinition
  /** Human-readable column name, used for the accessible popover label. */
  label: string
  clearLabel?: string
  /** Title of the filter section, shown opposite the clear button. */
  heading?: string
  /**
   * Selector of the ancestor the panel lines up with, resolved with `closest`.
   * Unset, the panel lines up with the trigger itself.
   */
  anchor?: string
  /** Offer the column's sort directions above the filter. */
  sortable?: boolean
  /**
   * Labels of the columns the table is already sorted by ahead of this one.
   * Non-empty, the panel also offers to extend that sort by this column.
   */
  extendsSortOf?: string[]
}>()

const model = defineModel<ColumnFilterValue<FilterField> | undefined>({ default: undefined })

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
}>()

const { _t } = usei18n()

const monitoringService = inject(MONITORING_SERVICE, null)

// A filter type whose input is only judged once the user commits - an age span,
// say - exposes `validate`. Apply asks it before writing the draft back, and a
// refusal keeps the popover open on the error it has just revealed.
const content = ref<{ validate?: () => boolean } | null>(null)

function validateContent(): boolean {
  return content.value?.validate?.() ?? true
}

function onOpenChange(open: boolean): void {
  if (open) {
    monitoringService?.beginAutoPause()
  } else {
    monitoringService?.endAutoPause()
  }
  emit('openChange', open)
}
</script>

<template>
  <FilterPopover
    v-model="model"
    v-model:sort="sort"
    v-model:extended-sort="extendedSort"
    :label="label"
    :clear-label="clearLabel ?? _t('Clear')"
    :heading="heading ?? null"
    :anchor="anchor ?? null"
    :sortable="sortable ?? false"
    :extends-sort-of="extendsSortOf ?? []"
    :arrow-navigation="!ARROW_NAV_DISABLED_TYPES.has(definition.type)"
    :before-apply="validateContent"
    @open-change="onOpenChange"
  >
    <template #trigger="triggerProps">
      <slot name="trigger" v-bind="triggerProps" />
    </template>
    <template #default="{ draft, update, setValid }">
      <component
        :is="FILTER_COMPONENTS[definition.type]"
        ref="content"
        :model-value="draft"
        :definition="definition"
        @update:model-value="update"
        @update:valid="setValid"
      />
    </template>
  </FilterPopover>
</template>
