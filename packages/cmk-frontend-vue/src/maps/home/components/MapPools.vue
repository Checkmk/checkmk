<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The rotation pools a listed map is in, shown to every user who sees the map;
a click on one starts it. The first few stand for the rest, as the host and
service details show labels, so a map in dozens of pools keeps the size of its
card and its row.
-->
<script setup lang="ts">
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import { useStartPool } from '@/maps/home/composables/useStartPool'
import type { MapRead } from '@/maps/types/api'
import {
  type ItemAction,
  type LabelCellItem,
  labelItemText
} from '@/monitoring/shared/components/cell/labelCellItem'
import OverviewChips from '@/monitoring/shared/components/slide-in/OverviewChips.vue'

const props = withDefaults(
  defineProps<{
    map: MapRead
    /** How many pools are shown before the rest is offered. */
    shown?: number
  }>(),
  // As many as Setup's host list shows of a host's labels.
  { shown: 3 }
)

const { _t } = usei18n()
const startPool = useStartPool()

const items = computed<LabelCellItem[]>(() =>
  props.map.rotation_pools.map((pool) => ({ text: untranslated(pool), variant: 'outline' }))
)

const start: ItemAction = {
  title: (item) => _t('Start rotation pool %{pool}', { pool: labelItemText(item) })
}
</script>

<template>
  <OverviewChips
    v-if="items.length"
    :items="items"
    :limit="shown"
    :action="start"
    @select="startPool(labelItemText($event))"
  />
</template>
