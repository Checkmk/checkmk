<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

const { _t } = usei18n()

const props = withDefaults(
  defineProps<{
    total?: number
    /** Whether some sites could not be reached, so the total covers only the others. */
    partial?: boolean
  }>(),
  { total: 0, partial: false }
)

const label = computed(() =>
  props.partial
    ? _t('Total rows of reachable sites: %{total}', { total: props.total })
    : _t('Total rows: %{total}', { total: props.total })
)
const shortLabel = computed(() =>
  props.partial
    ? _t('Total (partial): %{total}', { total: props.total })
    : _t('Total: %{total}', { total: props.total })
)
</script>

<template>
  <p v-if="total > 0" class="monitoring-total-count">
    <span class="monitoring-total-count__long">{{ label }}</span>
    <span class="monitoring-total-count__short">{{ shortLabel }}</span>
  </p>
</template>

<style scoped lang="scss">
@use 'cmk-ui-library/styles/breakpoints' as bp;

.monitoring-total-count {
  margin: 0;
  white-space: nowrap;
}

.monitoring-total-count__short {
  display: none;
}

/* Inside a container narrower than S the label is shortened to "Total: N". */
@include bp.container-below(s) {
  .monitoring-total-count__long {
    display: none;
  }

  .monitoring-total-count__short {
    display: inline;
  }
}
</style>
