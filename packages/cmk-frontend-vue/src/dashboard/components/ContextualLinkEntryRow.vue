<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Says where one link of a widget element leads and what it passes on: the target page, the
filters of the element, and the dashboard filters and time range that travel along.
-->
<script setup lang="ts">
import { computed } from 'vue'

import { contextualLinkDetails, useFilterTitle } from '@/dashboard/lib/contextualLinkDetails'
import type { ContextualLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

const props = defineProps<{
  entry: ContextualLinkEntry
}>()

const filterTitle = useFilterTitle()
const details = computed(() => contextualLinkDetails(props.entry, filterTitle))
</script>

<template>
  <span class="db-contextual-link-entry-row">
    <span>
      <span class="db-contextual-link-entry-row__title">{{ entry.title }}</span>
      <template v-if="entry.description"> · {{ entry.description }}</template>
    </span>
    <span v-for="detail in details" :key="detail" class="db-contextual-link-entry-row__detail">
      {{ detail }}
    </span>
  </span>
</template>

<style scoped>
.db-contextual-link-entry-row {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-1);
  white-space: normal;
}

.db-contextual-link-entry-row__title {
  font-weight: var(--font-weight-bold);
}

.db-contextual-link-entry-row__detail {
  color: var(--font-color-dimmed);
}
</style>
