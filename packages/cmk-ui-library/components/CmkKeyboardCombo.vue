<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkKeyboardKey from 'cmk-ui-library/components/CmkKeyboardKey.vue'
import { comboLabels } from 'cmk-ui-library/lib/keyboardHelp'
import { computed } from 'vue'

export interface CmkKeyboardComboProps {
  /** Alternatives, each a key combination as the keyboard help registry lists it. */
  combos: readonly (readonly string[])[]
}

const props = defineProps<CmkKeyboardComboProps>()

const labelled = computed(() => props.combos.map((combo) => comboLabels(combo)))
</script>

<template>
  <span class="cmk-keyboard-combo">
    <template v-for="(labels, comboIndex) in labelled" :key="comboIndex">
      <span v-if="comboIndex > 0" class="cmk-keyboard-combo__separator">/</span>
      <template v-for="(label, labelIndex) in labels" :key="labelIndex">
        <span v-if="labelIndex > 0" class="cmk-keyboard-combo__separator">+</span>
        <CmkKeyboardKey :keyboard-key="label" class="cmk-keyboard-combo__key" />
      </template>
    </template>
  </span>
</template>

<style scoped>
.cmk-keyboard-combo {
  display: inline-flex;
  flex-wrap: wrap;
  gap: var(--dimension-2);
  align-items: center;
  white-space: nowrap;
}

.cmk-keyboard-combo__separator {
  color: var(--font-color-dimmed);
}

.cmk-keyboard-combo__key.cmk-keyboard-combo__key {
  margin: 0;
}
</style>
