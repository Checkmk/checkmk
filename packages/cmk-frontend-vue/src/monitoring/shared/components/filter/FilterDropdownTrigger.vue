<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'

defineProps<{
  label: string
  isOpen: boolean
  isActive: boolean
  panelId: string
}>()

const emit = defineEmits<{ toggle: [] }>()
</script>

<template>
  <button
    type="button"
    class="monitoring-filter-dropdown-trigger"
    :class="{ 'monitoring-filter-dropdown-trigger--open': isOpen }"
    :title="label"
    :aria-label="label"
    :aria-expanded="isOpen"
    :aria-controls="panelId"
    @click="emit('toggle')"
  >
    <CmkMultitoneIcon name="more-actions" primary-color="font" aria-hidden="true" size="small" />
    <span v-if="isActive" class="monitoring-filter-dropdown-trigger__dot" aria-hidden="true"></span>
  </button>
</template>

<style scoped>
.monitoring-filter-dropdown-trigger {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  height: 100%;
  padding: var(--dimension-2);
  background: transparent;
  border: none;
  margin: 0;
  color: inherit;
  cursor: pointer;
  border-radius: 0;
  width: var(--dimension-8);
  justify-content: center;

  &:focus-visible {
    outline: 1px solid var(--success);
    outline-offset: 2px;
  }

  &:disabled {
    color: inherit;
    cursor: default;
    background: transparent;
    filter: none;
  }

  &:not(:disabled):hover {
    background-color: var(--ux-theme-3);
  }
}

.monitoring-filter-dropdown-trigger--open {
  background-color: var(--ux-theme-3);
}

.monitoring-filter-dropdown-trigger__dot {
  position: absolute;
  top: var(--dimension-3);
  right: var(--dimension-3);
  width: var(--dimension-3);
  height: var(--dimension-3);
  border-radius: 50%;
  background: var(--success);
}
</style>
