<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import { computed } from 'vue'

import { useInjectDrillDownSource } from '@/dashboard/composables/useDrillDownSource'
import { contextualLinkEntries } from '@/dashboard/lib/contextualLinkUrl'
import type { LinkProperties, ResolvedLink, VisualContext } from '@/dashboard/types/widget'
import { useTimeRangeVariables } from '@/graphing/GlobalTimePicker/timeRangeUrl'

import ContextualLinkAnchor from './ContextualLinkAnchor.vue'

const props = defineProps<{
  links: ResolvedLink[]
  linkProperties: LinkProperties
  filters: VisualContext
  /** The URL of a link with deferred filters, by the link's index. */
  deferredHref?: ((linkIndex: number) => string) | undefined
}>()

const open = defineModel<boolean>('open', { default: false })
const pinned = defineModel<boolean>('pinned', { default: false })

defineSlots<{
  default(props: { several: boolean }): unknown
  /** Shown in the menu above the links, such as the data of the element. */
  header?(): unknown
}>()

const drillDownSource = useInjectDrillDownSource()
const timeRange = useTimeRangeVariables()

const entries = computed(() =>
  contextualLinkEntries(
    props.links,
    props.linkProperties,
    props.filters,
    timeRange.value,
    drillDownSource.value,
    props.deferredHref
  )
)
</script>

<template>
  <ContextualLinkAnchor v-model:open="open" v-model:pinned="pinned" :entries="entries" in-svg>
    <template #default="{ several }">
      <slot :several="several" />
    </template>
    <template v-if="$slots.header" #header>
      <slot name="header" />
    </template>
  </ContextualLinkAnchor>
</template>
