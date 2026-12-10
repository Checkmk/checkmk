<!--
Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import { computed, inject } from 'vue'

import { formDataKey } from '@/quick-setup/keys'

import { type DialogWidgetProps } from './widget_types'

const props = defineProps<DialogWidgetProps>()

const formData = inject(formDataKey, undefined)

const visible = computed(() => {
  const condition = props.condition
  if (!condition) {
    return true
  }
  return Object.values(formData?.value ?? {}).some((stageData) => {
    const value = stageData[condition.form_spec_id]
    return typeof value === 'object' && value !== null && condition.key in value
  })
})
</script>

<template>
  <CmkAlert v-if="visible" :text="props.text" :variant="props.variant ?? 'info'" />
</template>
