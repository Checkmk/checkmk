<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkLabel from 'cmk-ui-library/components/CmkLabel.vue'
import type { CmkWizardStepProps } from 'cmk-ui-library/components/CmkWizard'
import { CmkWizardButton, CmkWizardStep } from 'cmk-ui-library/components/CmkWizard'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkInput from 'cmk-ui-library/components/user-input/CmkInput.vue'
import CmkLabelRequired from 'cmk-ui-library/components/user-input/CmkLabelRequired.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import useId from 'cmk-ui-library/lib/useId'
import { computed, onMounted, ref } from 'vue'

import {
  configNameFormatErrors,
  configNameTakenErrors,
  nextAvailableConfigName
} from '@/lib/configuration-name'

import { listAlertNames } from '@/mode-alerts/alert-client'
import type { AlertModel } from '@/mode-alerts/types'

const NAME_PREFIX = 'alert_config_'

const { _t } = usei18n()

defineProps<CmkWizardStepProps>()

const model = defineModel<AlertModel>({ required: true })

const nameFieldId = useId()
const displayErrors = ref(false)
const takenErrors = ref<string[]>([])

const formatErrors = computed(() =>
  displayErrors.value ? configNameFormatErrors(model.value.configurationName) : []
)
const nameErrors = computed(() => [...formatErrors.value, ...takenErrors.value])

onMounted(async () => {
  if (model.value.configurationName !== '') {
    return
  }
  let existingNames: string[] = []
  try {
    existingNames = await listAlertNames()
  } catch {
    // Fall back to the first slot.
  }
  if (model.value.configurationName === '') {
    model.value.configurationName = nextAvailableConfigName(existingNames, NAME_PREFIX)
  }
})

async function validate(): Promise<boolean> {
  displayErrors.value = true
  takenErrors.value = []
  if (formatErrors.value.length > 0) {
    return false
  }
  try {
    takenErrors.value = configNameTakenErrors(model.value.configurationName, await listAlertNames())
  } catch {
    takenErrors.value = [_t('Failed to validate the configuration name. Please try again.')]
  }
  return takenErrors.value.length === 0
}
</script>

<template>
  <CmkWizardStep :index="index" :is-completed="isCompleted">
    <template #header>
      <CmkHeading type="h3">{{ _t('Set configuration properties') }}</CmkHeading>
    </template>

    <template #content>
      <div class="mode-alerts-name-step">
        <CmkLabel :for="nameFieldId">
          {{ _t('Configuration name') }}
          <CmkLabelRequired />
        </CmkLabel>
        <CmkInput
          :id="nameFieldId"
          v-model="model.configurationName"
          type="text"
          field-size="large"
          :placeholder="`${NAME_PREFIX}1`"
          :external-errors="nameErrors"
          aria-required="true"
        />
      </div>
    </template>

    <template #actions>
      <CmkWizardButton type="next" :validation-cb="validate" />
    </template>
  </CmkWizardStep>
</template>

<style scoped>
.mode-alerts-name-step {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
  max-width: 620px;
}
</style>
