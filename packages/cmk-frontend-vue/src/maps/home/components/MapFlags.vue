<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The map-management flags shown on a listed map: kept out of the Monitor menu,
and rotation. Shown by both the card grid and the table, so they are described
once.

A card has room for a chip and reads as a tile; a table row does not. Hence the
two variants over one set of flags. The chips stay neutral: a flag is a setting,
not a state.
-->
<script setup lang="ts">
import CmkChip from 'cmk-ui-library/components/CmkChip.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { computed } from 'vue'

import type { MapRead } from '@/maps/types/api'

interface Flag {
  id: 'not-in-menu' | 'rotation'
  label: TranslatedString
  title: string
}

const props = withDefaults(defineProps<{ map: MapRead; variant?: 'chip' | 'text' }>(), {
  variant: 'chip'
})

const { _t } = usei18n()

const flags = computed<Flag[]>(() => {
  const present: Flag[] = []
  if (props.map.hide_in_monitor_menu) {
    present.push({
      id: 'not-in-menu',
      label: _t('Not in menu'),
      title: _t('Not shown in the Monitor menu')
    })
  }
  const interval = props.map.rotation_interval
  const pools = props.map.rotation_pools.join(', ')
  if (interval > 0 || pools) {
    present.push({
      id: 'rotation',
      label: pools ? untranslated(`↻ ${pools}`) : _t('↻ Rotates'),
      title:
        interval > 0 && pools
          ? _t('Rotates every %{n} seconds, part of the rotation pools %{pools}', {
              n: interval,
              pools
            })
          : interval > 0
            ? _t('Rotates every %{n} seconds', { n: interval })
            : _t('Part of the rotation pools %{pools}', { pools })
    })
  }
  return present
})
</script>

<template>
  <template v-if="variant === 'chip'">
    <CmkChip
      v-for="flag in flags"
      :key="flag.id"
      as-div
      size="small"
      variant="outline"
      color="others"
      :title="flag.title"
    >
      {{ flag.label }}
    </CmkChip>
  </template>
  <template v-else>
    <span v-for="flag in flags" :key="flag.id" class="maps-map-flags__flag" :title="flag.title">
      {{ flag.label }}
    </span>
  </template>
</template>

<style scoped>
.maps-map-flags__flag {
  flex-shrink: 0;
  color: var(--font-color-dimmed);
}
</style>
