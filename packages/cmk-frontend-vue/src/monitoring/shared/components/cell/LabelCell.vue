<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton/CmkButton.vue'
import type { Sizes } from 'cmk-ui-library/components/CmkTag.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, inject, nextTick, onMounted, ref, watch } from 'vue'

import ItemTag from '../ItemTag.vue'
import { COLUMN_LAYOUT_KEY, WRAPS_TEXT } from '../MonitoringTableContext'
import BaseCell from './BaseCell.vue'
import { type ItemAction, type LabelCellItem, labelItemText } from './labelCellItem'

export interface LabelCellProps {
  items: LabelCellItem[]
  size?: Sizes | undefined
  columnId?: string | undefined
  action?: ItemAction | undefined
}

const props = defineProps<LabelCellProps>()

defineEmits<{ select: [item: LabelCellItem] }>()

const { _t } = usei18n()

/** Wrapping shows every entry on as many lines as it takes, so there is nothing to measure. */
const wrapsText = inject(WRAPS_TEXT, () => ref(false), true)

const row = ref<HTMLElement | null>(null)
const expanded = ref(false)
const measuring = ref(!wrapsText.value)
const itemEnds = ref<number[]>([])
const overflowReserve = ref(0)
const measuredRowWidth = ref(0)

/**
 * The table already tracks every column's width and shares it, so the row's own width follows from
 * that rather than from a second observer per row - these cells are rendered by a virtualizer that
 * mounts and unmounts them on every scroll tick.
 */
const columns = inject(COLUMN_LAYOUT_KEY, null)
const columnWidth = computed(() =>
  props.columnId ? (columns?.value.get(props.columnId)?.width ?? null) : null
)

/** What the cell's padding takes off the column, captured while measuring. */
const rowInset = ref(0)

const rowWidth = computed(() =>
  columnWidth.value === null ? measuredRowWidth.value : columnWidth.value - rowInset.value
)

/**
 * While measuring, every item plus the overflow button is laid out at its natural width in a
 * single non-wrapping row, so the right edge each item ends at can be read off the DOM. Those
 * edges already include the gaps between the items, and they stay valid until either the items or
 * the column width change.
 *
 * At least one item is always shown: a single item too wide for the column is ellipsised instead.
 */
const fittingCount = computed(() => {
  if (measuring.value || itemEnds.value.length === 0) {
    return props.items.length
  }
  const total = itemEnds.value.length
  for (let count = total; count > 1; count -= 1) {
    const reserve = count < total ? overflowReserve.value : 0
    if (itemEnds.value[count - 1]! + reserve <= rowWidth.value) {
      return count
    }
  }
  return 1
})

const hasOverflow = computed(() => fittingCount.value < props.items.length)
const visibleItems = computed(() =>
  wrapsText.value || expanded.value || measuring.value
    ? props.items
    : props.items.slice(0, fittingCount.value)
)
const hiddenCount = computed(() => props.items.length - fittingCount.value)

/**
 * While measuring nothing is hidden yet, so the button would be sized for "+0" and reserve too
 * little for the "+12" it may end up showing. Measuring the largest count it could ever reach
 * keeps the reserve an upper bound.
 */
const overflowLabel = computed(() =>
  measuring.value ? `+${Math.max(props.items.length - 1, 0)}` : `+${hiddenCount.value}`
)

/**
 * An entry too wide for the cell is ellipsised to what is left once the "+X" button has its room,
 * so the button never ends up clipped by the row. While measuring nothing caps an entry: a cap is
 * a width the entry could shrink to, and the measurement is after the width it wants.
 */
const tagMaxWidth = computed(() => {
  if (wrapsText.value) {
    return '100%'
  }
  if (measuring.value) {
    return 'none'
  }
  return hasOverflow.value && !expanded.value ? `calc(100% - ${overflowReserve.value}px)` : '100%'
})

/**
 * A row that has not been laid out yet - mounted inside a hidden ancestor, or measured before the
 * table settled on its widths - reports zero-width rectangles for everything. Reading "they all
 * fit" off that would drop the overflow button for the life of the cell, and a cell that lost it
 * looks exactly like one with room to spare.
 */
function isLaidOut(element: HTMLElement, items: DOMRect[]): boolean {
  return element.clientWidth > 0 && items.every((rect) => rect.width > 0)
}

async function measure(): Promise<void> {
  if (wrapsText.value) {
    measuring.value = false
    return
  }
  measuring.value = true
  await nextTick()
  const element = row.value
  if (!element || wrapsText.value) {
    return
  }
  const rowLeft = element.getBoundingClientRect().left
  const items = Array.from(element.querySelectorAll<HTMLElement>('[data-label-cell-item]')).map(
    (node) => node.getBoundingClientRect()
  )
  if (props.items.length > 0 && !isLaidOut(element, items)) {
    // Stays measuring, so every entry is on show meanwhile and this runs again once the row has a
    // width: through the column it belongs to, or through the next frame.
    requestAnimationFrame(() => {
      if (measuring.value) {
        void measure()
      }
    })
    return
  }
  itemEnds.value = items.map((rect) => rect.right - rowLeft)
  const button = element.querySelector<HTMLElement>('[data-label-cell-overflow]')
  const lastItem = items[items.length - 1]
  overflowReserve.value =
    button && lastItem
      ? button.getBoundingClientRect().right - lastItem.right
      : (button?.getBoundingClientRect().width ?? 0)
  measuredRowWidth.value = element.clientWidth
  rowInset.value = columnWidth.value === null ? 0 : columnWidth.value - element.clientWidth
  measuring.value = false
}

onMounted(() => {
  void measure()
})

// Keyed on the entries themselves: a poll that hands the row an equal-but-new array must not
// trigger another measuring pass.
watch(
  () => props.items.map(labelItemText).join('\u0000'),
  () => {
    expanded.value = false
    void measure()
  }
)

watch(wrapsText, () => {
  expanded.value = false
  void measure()
})

// The width the table hands down can arrive after the row mounted, and the inset the measurement
// takes off it is only right once it has. A later change of that width `fittingCount` follows on
// its own; the first one has to be measured against.
watch(columnWidth, (width, previous) => {
  if (width !== null && previous === null) {
    void measure()
  }
})
</script>

<template>
  <BaseCell interactive class="monitoring-label-cell" :column-id="columnId">
    <template #default>
      <div
        ref="row"
        class="monitoring-label-cell__row"
        :class="{
          'monitoring-label-cell__row--measuring': measuring,
          'monitoring-label-cell__row--expanded': expanded && !measuring,
          'monitoring-label-cell__row--wrap': wrapsText
        }"
      >
        <ItemTag
          v-for="(item, index) in visibleItems"
          :key="`${index}-${labelItemText(item)}`"
          data-label-cell-item
          class="monitoring-label-cell__tag"
          :style="{ maxWidth: tagMaxWidth }"
          :item="item"
          :size="size"
          spacing="none"
          :action="action"
          @select="$emit('select', $event)"
        />
        <CmkButton
          v-if="!wrapsText && (measuring || (hasOverflow && !expanded))"
          data-label-cell-overflow
          class="monitoring-label-cell__overflow"
          size="small"
          variant="text"
          :aria-label="_t('Show all %{count} entries', { count: items.length })"
          @click="expanded = true"
        >
          {{ overflowLabel }}
        </CmkButton>
        <CmkButton
          v-if="expanded && !measuring"
          class="monitoring-label-cell__overflow"
          size="small"
          variant="text"
          @click="expanded = false"
        >
          {{ _t('show less') }}
        </CmkButton>
      </div>
    </template>
  </BaseCell>
</template>

<style scoped>
.monitoring-label-cell__row {
  display: flex;
  flex-flow: row nowrap;
  gap: var(--dimension-3);
  align-items: center;
  width: 100%;
  min-width: 0;
  overflow: hidden;
}

.monitoring-label-cell__row--measuring {
  visibility: hidden;
}

.monitoring-label-cell__row--expanded,
.monitoring-label-cell__row--wrap {
  flex-flow: row wrap;
  overflow: visible;
}

/**
 * The row's gap is the only spacing between entries, so the tag's own horizontal margin is
 * dropped. Its line height comes from the cell otherwise, which would keep every tag the same
 * height no matter its size.
 */
.monitoring-label-cell__tag {
  flex: 0 1 auto;
  margin: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  line-height: normal;
}

.monitoring-label-cell__row--wrap .monitoring-label-cell__tag {
  text-align: start;
  white-space: normal;
  overflow-wrap: anywhere;
}

.monitoring-label-cell__row--measuring .monitoring-label-cell__tag {
  flex: 0 0 auto;
}

.monitoring-label-cell__overflow {
  flex: 0 0 auto;
}

/* stylelint-disable selector-pseudo-class-no-unknown */
/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.monitoring-label-cell :deep(.monitoring-base-cell__plain) {
  min-width: 0;
  width: 100%;
}
</style>
