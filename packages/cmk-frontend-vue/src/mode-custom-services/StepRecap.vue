<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { SummaryLine } from './querySummary'

defineProps<{ lines: SummaryLine[] }>()
</script>

<template>
  <dl class="mode-custom-services-step-recap">
    <template v-for="line in lines" :key="line.label">
      <dt class="mode-custom-services-step-recap__key">{{ line.label }}</dt>
      <dd class="mode-custom-services-step-recap__value">{{ line.value }}</dd>
    </template>
  </dl>
</template>

<style scoped>
.mode-custom-services-step-recap {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: var(--dimension-2) var(--dimension-4);
  margin: 0;
}

.mode-custom-services-step-recap__key {
  color: var(--font-color-dimmed);
}

.mode-custom-services-step-recap__value {
  margin: 0;
  font-family: monospace;
  overflow-wrap: anywhere;
}
</style>
