<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import CmkIconLink from 'cmk-ui-library/components/CmkIconLink.vue'
import CmkLink from 'cmk-ui-library/components/CmkLink.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type CSSProperties, computed, inject, useSlots } from 'vue'

import {
  OWN_CLICKS_ATTRIBUTE,
  closesPopup,
  useDeferredPlainClick
} from '@/monitoring/shared/plainClick'

import {
  COLUMN_LAYOUT_KEY,
  type CellBreakpoints,
  type ColumnJustify,
  justifyToFlex,
  resolveBreakpoint
} from '../MonitoringTableContext'
import type { CellHighlight } from './base/highlight'

export interface CellLink {
  href: string
  target: '_self' | '_blank' | string | undefined
  /**
   * How the link shows: `inline` (the default) underlines its content like the links of the
   * classic views, `cmk-link` makes it a CmkLink like the other links of the slide-ins, and
   * `icon` adds a link icon after it. A `cmk-link` link is meant for plain text, not for a
   * cell with a highlight: its hover underline would keep the link's colour.
   */
  variant?: 'inline' | 'cmk-link' | 'icon' | undefined
}

export type CellVerticalAlign = 'top' | 'middle'

export type CellBackground = 'ux-theme-2' | 'ux-theme-3'

const props = defineProps<{
  columnId?: string | undefined
  breakpoints?: CellBreakpoints | undefined
  linkedTo?: CellLink | undefined
  highlight?: CellHighlight | undefined
  justify?: ColumnJustify | undefined
  /** Acts on a click anywhere in the cell, offering its open-details icon as the button. */
  button?: boolean | undefined
  /** Names the open-details button for a screen reader. */
  buttonLabel?: TranslatedString | undefined
  /** Opens what a click on its row opens, so it shows its open-details icon on row hover. */
  main?: boolean | undefined
  /** Holds elements of its own to click, so a click in it never opens the row's details. */
  interactive?: boolean | undefined
  /** Acts on a click at once rather than after the wait for a double-click, so a double-click
   * cannot mark its text: for content where opening fast beats copying. */
  instant?: boolean | undefined
  verticalAlign?: CellVerticalAlign | undefined
  noWrap?: boolean | undefined
  background?: CellBackground | undefined
  fill?: boolean | undefined
}>()

const emit = defineEmits<{
  (event: 'click', payload: MouseEvent): void
}>()

const slots = useSlots()

const { _t } = usei18n()

const emitDeferred = useDeferredPlainClick((event) => emit('click', event))

function onActionClick(event: MouseEvent): void {
  if (!closesPopup(event)) {
    emit('click', event)
  }
}

function onCellClick(event: MouseEvent): void {
  if (props.button) {
    emitDeferred(event, props.instant === true)
  }
}

const columns = inject(COLUMN_LAYOUT_KEY, null)

const columnInfo = computed(() =>
  props.columnId ? (columns?.value.get(props.columnId) ?? null) : null
)

// Explicit prop wins; otherwise fall back to the column's alignment (meta.justify
// flows in through the layout), so the header and body align from one source.
const effectiveJustify = computed<ColumnJustify>(
  () => props.justify ?? columnInfo.value?.justify ?? 'left'
)
const justifyContent = computed(() => justifyToFlex(effectiveJustify.value))

const pinnedLeft = computed(() => columnInfo.value?.pinnedLeft ?? null)
const pinnedRight = computed(() => columnInfo.value?.pinnedRight ?? null)
const pinnedStyle = computed<CSSProperties>(() => {
  if (pinnedLeft.value !== null) {
    return { position: 'sticky', left: `${pinnedLeft.value}px`, zIndex: 1 }
  }
  if (pinnedRight.value !== null) {
    return { position: 'sticky', right: `${pinnedRight.value}px`, zIndex: 1 }
  }
  return {}
})
const cellWidth = computed(() => columnInfo.value?.width ?? Number.POSITIVE_INFINITY)

const activeSlot = computed<string>(() => {
  if (props.breakpoints) {
    const ranked = Object.entries(props.breakpoints)
      .map(([name, value]) => [name, resolveBreakpoint(value)] as const)
      .sort((a, b) => b[1] - a[1])
    for (const [name, threshold] of ranked) {
      if (cellWidth.value >= threshold && slots[name]) {
        return name
      }
    }
  }
  return 'default'
})

const highlightClasses = computed<string[]>(() => {
  const classes = ['monitoring-base-cell__highlight']
  if (props.highlight && props.highlight.active !== false) {
    classes.push(`monitoring-base-cell__highlight--color-${props.highlight.color}`)
  }
  return classes
})

const highlightStyle = computed<CSSProperties>(() =>
  props.highlight?.minWidth !== undefined ? { minWidth: `${props.highlight.minWidth}px` } : {}
)
</script>

<template>
  <td
    class="monitoring-base-cell"
    :data-column-id="columnId"
    :class="{
      'monitoring-base-cell--pinned': pinnedLeft !== null || pinnedRight !== null,
      'monitoring-base-cell--last-pinned': columnInfo?.isLastPinned,
      'monitoring-base-cell--first-pinned-right': columnInfo?.isFirstPinnedRight,
      'monitoring-base-cell--button': button === true,
      'monitoring-base-cell--main': button === true && main === true,
      'monitoring-base-cell--interactive': interactive === true,
      'monitoring-base-cell--vertical-middle': verticalAlign === 'middle',
      'monitoring-base-cell--no-wrap': noWrap === true,
      'monitoring-base-cell--with-aside': slots.aside !== undefined,
      'monitoring-base-cell--background-ux-theme-3': background === 'ux-theme-3',
      'monitoring-base-cell--fill': fill === true
    }"
    :style="pinnedStyle"
    v-bind="interactive || button ? { [OWN_CLICKS_ATTRIBUTE]: '' } : {}"
    @click="onCellClick"
  >
    <div v-if="button" class="monitoring-base-cell__clickable">
      <div v-if="highlight" :class="highlightClasses" :style="highlightStyle">
        <slot :name="activeSlot" />
      </div>
      <div v-else class="monitoring-base-cell__plain">
        <slot :name="activeSlot" />
      </div>
      <button
        type="button"
        class="monitoring-base-cell__action"
        :aria-label="buttonLabel ?? _t('Open details')"
        @click="onActionClick"
      >
        <CmkMultitoneIcon
          class="monitoring-base-cell__action-icon"
          name="open-details"
          :primary-color="{ custom: 'var(--font-color-secondary)' }"
          size="medium"
        />
      </button>
    </div>
    <CmkLink
      v-else-if="linkedTo && linkedTo.variant === 'cmk-link'"
      class="monitoring-base-cell__link monitoring-base-cell__link--cmk-link"
      :href="linkedTo.href"
      :target="linkedTo.target"
    >
      <div v-if="highlight" :class="highlightClasses" :style="highlightStyle">
        <slot :name="activeSlot" />
      </div>
      <div v-else class="monitoring-base-cell__plain">
        <slot :name="activeSlot" />
      </div>
    </CmkLink>
    <a
      v-else-if="linkedTo && linkedTo.variant !== 'icon'"
      class="monitoring-base-cell__link"
      :class="{ 'monitoring-base-cell__link--highlighted': highlight }"
      :href="linkedTo.href"
      :target="linkedTo.target"
    >
      <div v-if="highlight" :class="highlightClasses" :style="highlightStyle">
        <slot :name="activeSlot" />
      </div>
      <div v-else class="monitoring-base-cell__plain">
        <slot :name="activeSlot" />
      </div>
    </a>
    <div v-else class="monitoring-base-cell__wrapper">
      <div v-if="highlight" :class="highlightClasses" :style="highlightStyle">
        <slot :name="activeSlot" />
      </div>
      <div v-else class="monitoring-base-cell__plain">
        <slot :name="activeSlot" />
      </div>
      <CmkIconLink
        v-if="linkedTo && linkedTo.variant === 'icon'"
        class="monitoring-base-cell__link-icon"
        name="external"
        size="small"
        :href="linkedTo.href"
        :target="linkedTo.target"
      />
    </div>
    <div v-if="slots.aside" class="monitoring-base-cell__aside">
      <slot name="aside" />
    </div>
  </td>
</template>

<style scoped>
.monitoring-base-cell {
  vertical-align: top;
  min-height: 31px;
  line-height: 21px;
  text-align: v-bind(effectiveJustify);
  background-color: var(--ux-theme-2);

  /* A CmkLink brings its own look. `:where` keeps the rules below for a highlighted link
     winning by their specificity rather than by their order. */
  a:where(:not(.monitoring-base-cell__link--cmk-link)) {
    text-decoration: underline;
    color: var(--font-color) !important;

    &:hover {
      text-decoration: none;
    }
  }

  a.monitoring-base-cell__link--highlighted {
    text-decoration: none;

    &:hover {
      text-decoration: none;
    }
  }

  .monitoring-base-cell__link {
    display: flex;
    align-items: flex-start;
    min-height: 31px;
    justify-content: v-bind(justifyContent);
  }

  /* Keeps the cell's line height rather than CmkLink's own, as the other links of a cell do. */
  .monitoring-base-cell__link--cmk-link {
    line-height: inherit;
  }

  .monitoring-base-cell__wrapper {
    display: flex;
    align-items: flex-start;
    flex-direction: row;
    min-height: 31px;
    justify-content: v-bind(justifyContent);

    .monitoring-base-cell__link-icon {
      flex: 0 0 auto;
      margin: 0 var(--dimension-3) 0 var(--dimension-2);
    }
  }

  .monitoring-base-cell__clickable {
    display: flex;
    flex-direction: row;
    align-items: flex-start;
    justify-content: v-bind(justifyContent);
    width: 100%;
    min-height: 31px;
  }

  .monitoring-base-cell__action {
    display: flex;
    flex: 0 0 auto;
    align-self: center;
    padding: 0;
    margin: 0;
    background: transparent;
    border: none;
    cursor: pointer;

    &:focus-visible {
      --monitoring-base-cell-icon-visibility: visible;

      outline: 1px solid var(--success);
      outline-offset: -1px;
    }

    /* Counted in `HOST_CELL_CHROME` (hostCell.ts), so keep it in sync when resizing. */
    .monitoring-base-cell__action-icon {
      margin-left: var(--dimension-3);
      margin-right: var(--dimension-3);
      width: var(--dimension-6);
      height: var(--dimension-6);
      visibility: var(--monitoring-base-cell-icon-visibility, hidden);
    }
  }

  .monitoring-base-cell__plain {
    padding: 5px var(--dimension-4);
  }

  &.monitoring-base-cell--fill .monitoring-base-cell__plain {
    flex: 1 1 auto;
    min-width: 0;
  }

  /* Underline the name only, so the reserved icon slot stays undecorated. */
  .monitoring-base-cell__clickable .monitoring-base-cell__plain {
    min-width: 0;
    text-decoration: underline dotted;
    text-decoration-color: var(--font-underline-color);
    text-underline-offset: var(--dimension-2);
  }
}

/*
 * Text that may wrap, marked with this class by the cell component that renders it: the design's
 * line height instead of the cell's 21px (a 31px row less its padding). Its first line stays
 * centred in those 21px, wrapped or not, so one line still makes a 31px row. `1lh` is this
 * element's own line height, not the cell's.
 */
.monitoring-base-cell :slotted(.monitoring-base-cell__text) {
  line-height: normal;
  margin-block: calc((21px - 1lh) / 2);
}

.monitoring-base-cell--background-ux-theme-3 {
  background-color: var(--ux-theme-3);
}

/* Keeps the row's pointer off the gaps around the elements of its own, where a click does nothing. */
.monitoring-base-cell--interactive {
  cursor: auto;
}

.monitoring-base-cell--main {
  --monitoring-base-cell-icon-visibility: var(--monitoring-table-row-main-icon-visibility, hidden);
}

.monitoring-base-cell--button {
  position: relative;
  cursor: pointer;

  &:hover {
    --monitoring-base-cell-icon-visibility: visible;
  }
}

/* The aside keeps a slot of its own on the right, so the content (and the button's hover icon)
   never runs under it. It sits above the button's click area, to be clicked on its own. */
.monitoring-base-cell--with-aside {
  --monitoring-base-cell-aside-width: calc(var(--dimension-6) + 2 * var(--dimension-3));

  position: relative;
  padding-right: var(--monitoring-base-cell-aside-width);

  .monitoring-base-cell__aside {
    position: absolute;
    z-index: 1;
    top: 0;
    right: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    width: var(--monitoring-base-cell-aside-width);
    height: 31px;
  }
}

.monitoring-base-cell--vertical-middle {
  vertical-align: middle;

  .monitoring-base-cell__link,
  .monitoring-base-cell__wrapper,
  .monitoring-base-cell__clickable {
    align-items: center;
  }
}

.monitoring-base-cell--no-wrap {
  white-space: nowrap;
}

.monitoring-base-cell--pinned {
  background: var(--ux-theme-1);
  box-shadow: 0 0 0 1px var(--ux-theme-4);
}

.monitoring-base-cell--last-pinned::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  right: 0;
  width: 2px;
  pointer-events: none;
  background: var(--default-border-color);
}

.monitoring-base-cell--first-pinned-right::before {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 2px;
  pointer-events: none;
  background: var(--default-border-color);
}

.monitoring-base-cell__highlight {
  --cell-highlight-bar-width: 2px;
  --cell-highlight-bar-height: var(--dimension-7);

  display: flex;
  box-sizing: border-box;
  width: fit-content;
  min-height: 31px;
  align-items: center;
  justify-content: v-bind(justifyContent);
  gap: var(--dimension-4);
  margin: 0 var(--dimension-3);
  color: var(--cell-highlight-font-color, inherit);
}

.monitoring-base-cell--fill .monitoring-base-cell__highlight {
  flex: 1 1 auto;
  min-width: 0;
}

.monitoring-base-cell
  a.monitoring-base-cell__link--highlighted:hover
  .monitoring-base-cell__highlight {
  text-decoration: underline;
  text-decoration-color: currentcolor;
}

.monitoring-base-cell__highlight::after {
  content: '';
  flex: 0 0 auto;
  width: var(--cell-highlight-bar-width);
  height: var(--cell-highlight-bar-height);
  background: var(--cell-highlight-accent-color, transparent);
}

/* The accent bar holds across both themes; only the value adapts to its background. */
.monitoring-base-cell__highlight--color-default {
  --cell-highlight-accent-color: var(--status-color-neutral);
  --cell-highlight-font-color: var(--font-color-strong);
}

.monitoring-base-cell__highlight--color-success {
  --cell-highlight-accent-color: var(--status-color-success);
  --cell-highlight-font-color: var(--status-text-color-success);
}

.monitoring-base-cell__highlight--color-warning {
  --cell-highlight-accent-color: var(--status-color-warning);
  --cell-highlight-font-color: var(--status-text-color-warning);
}

.monitoring-base-cell__highlight--color-danger {
  --cell-highlight-accent-color: var(--status-color-error);
  --cell-highlight-font-color: var(--status-text-color-error-strong);
}

.monitoring-base-cell__highlight--color-unknown {
  --cell-highlight-accent-color: var(--status-color-unknown);
  --cell-highlight-font-color: var(--status-text-color-unknown);
}

.monitoring-base-cell__highlight--color-pending {
  --cell-highlight-accent-color: var(--status-color-pending-subtle);
  --cell-highlight-font-color: var(--status-text-color-pending);
}
</style>
