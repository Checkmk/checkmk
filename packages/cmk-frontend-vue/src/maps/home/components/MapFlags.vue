<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The map-management flags shown on a listed map to an administrator: kept out of
the Monitor menu. Shown by both the card grid and the table, so they are
described once.

A card has room for a chip and reads as a tile; a table row does not. Hence the
two variants. The chips stay neutral: a flag is a setting, not a state.
-->
<script setup lang="ts">
import CmkChip from 'cmk-ui-library/components/CmkChip.vue'
import usei18n from 'cmk-ui-library/lib/i18n'

import type { MapRead } from '@/maps/types/api'

withDefaults(defineProps<{ map: MapRead; variant?: 'chip' | 'text' }>(), {
  variant: 'chip'
})

const { _t } = usei18n()
</script>

<template>
  <template v-if="map.hide_in_monitor_menu">
    <CmkChip
      v-if="variant === 'chip'"
      as-div
      size="small"
      variant="outline"
      color="others"
      :title="_t('Not shown in the Monitor menu')"
    >
      {{ _t('Not in menu') }}
    </CmkChip>
    <span v-else class="maps-map-flags__flag" :title="_t('Not shown in the Monitor menu')">
      {{ _t('Not in menu') }}
    </span>
  </template>
</template>

<style scoped>
.maps-map-flags__flag {
  flex-shrink: 0;
  color: var(--font-color-dimmed);
}
</style>
