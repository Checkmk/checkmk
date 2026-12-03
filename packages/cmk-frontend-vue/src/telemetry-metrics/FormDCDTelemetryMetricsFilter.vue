<!--
Copyright (C) 2025 Checkmk GmbH - License: Checkmk Enterprise License
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import type { DcdTelemetryMetricsFilter } from 'cmk-shared-typing/typescript/vue_formspec_components'
import usei18n from 'cmk-ui-library/lib/i18n'
import { immediateWatch } from 'cmk-ui-library/lib/watch'
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { type ValidationMessages } from '@/form'

import FormTelemetryMetricsAttributes from './FormTelemetryMetricsAttributes.vue'

const props = defineProps<{
  spec: DcdTelemetryMetricsFilter
  backendValidation: ValidationMessages
}>()

const { _t } = usei18n()

const data = defineModel<DcdTelemetryMetricsFilter>('data', { required: true })

const attributesComponent = ref<InstanceType<typeof FormTelemetryMetricsAttributes> | null>(null)
const validation = ref<ValidationMessages>([])
immediateWatch(
  () => props.backendValidation,
  (messages) => {
    validation.value = messages
  }
)

function handleSubmit(event: SubmitEvent) {
  if (attributesComponent.value?.hasInvalidAttributes()) {
    event.preventDefault()
    validation.value = attributesComponent.value.getValidationMessages()
  } else {
    validation.value = []
  }
}

onMounted(() => {
  window.addEventListener('submit', handleSubmit)
})

onBeforeUnmount(() => {
  window.removeEventListener('submit', handleSubmit)
})
</script>

<template>
  <table>
    <tbody>
      <tr>
        <td>{{ _t('Attributes') }}</td>
        <td>
          <FormTelemetryMetricsAttributes
            ref="attributesComponent"
            v-model:attribute-filter="data.attribute_filter"
            v-model:backend-validation="validation"
            :label="_t('Attributes')"
            :static-resource-attribute-keys="['service.name']"
            :indent="true"
          />
        </td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
table {
  border-collapse: separate;
  border-spacing: 5px;
}

table td:first-child {
  vertical-align: top;
}
</style>
