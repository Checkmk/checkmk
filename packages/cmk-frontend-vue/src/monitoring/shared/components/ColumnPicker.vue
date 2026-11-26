<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { VisibilityState } from '@tanstack/vue-table'
import CmkButton from 'cmk-ui-library/components/CmkButton/CmkButton.vue'
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import ArrowDown from 'cmk-ui-library/components/graphics/ArrowDown.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, inject } from 'vue'

import { MONITORING_SERVICE } from './MonitoringTableContext'
import FilterColumnVisibility from './filter/FilterColumnVisibility.vue'
import FilterPopover from './filter/FilterPopover.vue'

const { _t } = usei18n()

const monitoringService = inject(MONITORING_SERVICE, null)

const visibility = computed<VisibilityState | undefined>({
  get: () => monitoringService?.columnVisibility.value,
  set: (value) => {
    if (value === undefined) {
      monitoringService?.resetColumnVisibility()
    } else {
      monitoringService?.updateColumnVisibility(value)
    }
  }
})

function alwaysApplicable(): boolean {
  return true
}

function onOpenChange(open: boolean): void {
  if (open) {
    monitoringService?.beginAutoPause()
  } else {
    monitoringService?.endAutoPause()
  }
}
</script>

<template>
  <FilterPopover
    v-model="visibility"
    :label="_t('columns')"
    :clear-label="_t('Back to default')"
    :heading="null"
    :anchor="null"
    :sortable="false"
    :extends-sort-of="[]"
    :arrow-navigation="true"
    :before-apply="alwaysApplicable"
    @open-change="onOpenChange"
  >
    <template #trigger="{ toggle, isOpen, panelId }">
      <CmkButton
        variant="optional"
        size="small"
        class="monitoring-column-picker__trigger"
        :class="{ 'monitoring-column-picker__trigger--active': isOpen }"
        :title="_t('Show or hide columns')"
        :aria-label="_t('Show or hide columns')"
        :aria-expanded="isOpen"
        :aria-controls="panelId"
        @click="toggle"
      >
        <CmkMultitoneIcon
          name="columns"
          :primary-color="{ custom: 'var(--interactive-icon-color)' }"
          :secondary-color="{ custom: 'var(--interactive-icon-color-secondary)' }"
          aria-hidden="true"
        />
        <ArrowDown
          class="monitoring-column-picker__dropdown-icon"
          :class="{ 'monitoring-column-picker__dropdown-icon--rotated': isOpen }"
          aria-hidden="true"
        />
      </CmkButton>
    </template>
    <template #default="{ draft, update }">
      <FilterColumnVisibility :model-value="draft" @update:model-value="update" />
    </template>
  </FilterPopover>
</template>

<style scoped>
.monitoring-column-picker__trigger {
  gap: var(--dimension-2);
  padding: 0 var(--dimension-3, 4px);
}

.monitoring-column-picker__dropdown-icon {
  width: 8px;
  height: 8px;

  &.monitoring-column-picker__dropdown-icon--rotated {
    transform: rotate(180deg);
  }
}
</style>
