<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script lang="ts">
import { type PanelConfigFor } from '@ucl/_ucl/components/detail-page'

import codeExample from './UclCmkKeyboardComboCodeExample.vue?raw'

export const panelConfig = {
  combos: {
    type: 'string-array' as const,
    title: 'Combinations',
    help: 'One combination per line, its keys joined by "+", e.g. "Shift+F10". Several lines are shown as alternatives.',
    initialState: ['Alt+k']
  }
} satisfies PanelConfigFor<typeof CmkKeyboardCombo>
</script>

<script setup lang="ts">
import {
  PanelStateCreator,
  UclDetailPageAccessibility,
  UclDetailPageCodeExample,
  UclDetailPageComponent,
  UclDetailPageHeader,
  UclDetailPageLayout,
  UclPropertiesPanel
} from '@ucl/_ucl/components/detail-page'
import CmkKeyboardCombo from 'cmk-ui-library/components/CmkKeyboardCombo.vue'
import { computed } from 'vue'

defineProps<{ screenshotMode: boolean }>()

const propState = new PanelStateCreator<typeof CmkKeyboardCombo>().createRef(panelConfig)

const combos = computed(() =>
  propState.value.combos.filter((line) => line !== '').map((line) => line.split('+'))
)
</script>

<template>
  <UclDetailPageLayout>
    <UclDetailPageHeader>CmkKeyboardCombo</UclDetailPageHeader>

    <UclDetailPageComponent>
      <CmkKeyboardCombo :combos="combos" />

      <template #properties>
        <UclPropertiesPanel v-model="propState" :config="panelConfig" />
      </template>
    </UclDetailPageComponent>

    <UclDetailPageCodeExample :code="codeExample" />

    <UclDetailPageAccessibility :data="[]" />
  </UclDetailPageLayout>
</template>
