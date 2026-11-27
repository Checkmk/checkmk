<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Makes its slot a link: hovering it shows a menu of where its entries lead. One entry leads
straight to it on a click, several are chosen from the menu, none leave the slot as it is. The
slot learns whether there are several, so it can show the menu arrow.
-->
<script setup lang="ts">
import { useInjectDashboardEditing } from '@/dashboard/composables/useDashboardEditing'
import type { ContextualLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

import ContextualLinkMenu from './ContextualLinkMenu.vue'

defineProps<{
  entries: ContextualLinkEntry[]
  title?: string | undefined
  inSvg?: boolean
}>()

const open = defineModel<boolean>('open', { default: false })
const pinned = defineModel<boolean>('pinned', { default: false })

defineSlots<{
  default(props: { several: boolean }): unknown
  /** Shown in the menu above the links, such as the data of the element. */
  header?(): unknown
}>()

// While the dashboard is edited, a link only shows that it is there: following it would leave
// the unsaved changes, and a click on it would get in the way of moving the widget.
const editing = useInjectDashboardEditing()
</script>

<template>
  <component
    :is="inSvg ? 'g' : 'span'"
    v-if="editing && entries.length > 0"
    class="db-contextual-link-anchor db-contextual-link-anchor--editing"
    :title="title"
  >
    <slot :several="entries.length > 1" />
  </component>
  <ContextualLinkMenu
    v-else-if="entries.length > 0"
    v-model:open="open"
    v-model:pinned="pinned"
    :entries="entries"
    :in-svg="inSvg"
  >
    <a
      v-if="entries.length === 1"
      class="db-contextual-link-anchor"
      :href="entries[0]!.href"
      :title="title"
    >
      <slot :several="false" />
    </a>
    <a v-else role="button" tabindex="0" class="db-contextual-link-anchor" :title="title">
      <slot :several="true" />
    </a>
    <template v-if="$slots.header" #header>
      <slot name="header" />
    </template>
  </ContextualLinkMenu>
  <slot v-else :several="false" />
</template>

<style>
/* Unscoped: the text and the arrow are the callers' slot content, in HTML and in SVG figures. */
.db-contextual-link-anchor {
  display: inline-flex;
  align-items: center;
  gap: var(--dimension-2);
  max-width: 100%;
  color: inherit;
  text-decoration: none;
  cursor: pointer;
}

.db-contextual-link-anchor--editing {
  cursor: inherit;
}

.db-contextual-link-anchor__text {
  font-weight: var(--font-weight-semibold);
}

.db-contextual-link-anchor__arrow {
  display: inline-block;
  vertical-align: middle;
  opacity: 0.7;
}

.db-contextual-link-anchor:is(
  :hover,
  :focus-visible,
  [aria-expanded='true'],
  .db-contextual-link-anchor--editing
) {
  .db-contextual-link-anchor__text {
    text-decoration: underline;
  }

  .db-contextual-link-anchor__arrow {
    opacity: 1;
  }
}
</style>
