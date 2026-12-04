<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton/CmkButton.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, ref } from 'vue'

import ItemTag from '@/monitoring/shared/components/ItemTag.vue'
import {
  type ItemAction,
  type LabelCellItem,
  labelItemText
} from '@/monitoring/shared/components/cell/labelCellItem'

const DEFAULT_LIMIT = 5

const props = withDefaults(
  defineProps<{
    items: LabelCellItem[]
    limit?: number | undefined
    action?: ItemAction | undefined
  }>(),
  { limit: DEFAULT_LIMIT }
)

defineEmits<{ select: [item: LabelCellItem] }>()

const { _t } = usei18n()

const expanded = ref(false)

const hasOverflow = computed(() => props.items.length > props.limit)
const visibleItems = computed(() =>
  expanded.value ? props.items : props.items.slice(0, props.limit)
)
</script>

<template>
  <div class="monitoring-overview-chips">
    <ItemTag
      v-for="item in visibleItems"
      :key="labelItemText(item)"
      :item="item"
      size="small"
      spacing="none"
      :action="action"
      @select="$emit('select', $event)"
    />
    <CmkButton
      v-if="hasOverflow"
      size="small"
      variant="text"
      :aria-expanded="expanded"
      :aria-label="
        expanded
          ? undefined
          : _t('+%{hidden}, show all %{count} entries', {
              hidden: items.length - limit,
              count: items.length
            })
      "
      @click="expanded = !expanded"
    >
      {{ expanded ? _t('show less') : `+${items.length - limit}` }}
    </CmkButton>
  </div>
</template>

<style scoped>
.monitoring-overview-chips {
  display: flex;
  flex-flow: row wrap;
  gap: var(--dimension-3);
  align-items: center;
}
</style>
