<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkHelpText from 'cmk-ui-library/components/CmkHelpText.vue'
import CmkLabel from 'cmk-ui-library/components/CmkLabel.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import CmkInput from 'cmk-ui-library/components/user-input/CmkInput.vue'
import CmkLabelRequired from 'cmk-ui-library/components/user-input/CmkLabelRequired.vue'
import { CmkApiError } from 'cmk-ui-library/lib/error'
import usei18n from 'cmk-ui-library/lib/i18n'
import useId from 'cmk-ui-library/lib/useId'
import { ref, watch } from 'vue'

import { DEFAULT_HOST_NAME_TEMPLATE, hostNameTemplateErrors } from './hostNameTemplate'

const { _t } = usei18n()

const headingId = useId()
const inputId = useId()

// The template of the DCD connection the Quick Setup creates.
const hostNameTemplate = defineModel<string>({ required: true })

const errors = ref<string[]>([])

// The errors are about the template as it was checked, not as the user is changing it.
watch(hostNameTemplate, () => {
  errors.value = []
})

async function validate(): Promise<boolean> {
  const checked = hostNameTemplate.value
  let verdict: string[]
  try {
    verdict = await hostNameTemplateErrors(checked, _t)
  } catch (error) {
    // A client error, e.g. a missing permission, does not go away by trying again: say why.
    verdict = [
      error instanceof CmkApiError && error.statusCode < 500
        ? error.message
        : _t('Failed to validate the host name template. Please try again.')
    ]
  }
  // Edited while being checked: the verdict is about a template the user no longer has, so check
  // the one they have now.
  if (hostNameTemplate.value !== checked) {
    return validate()
  }
  errors.value = verdict
  return verdict.length === 0
}

defineExpose({ validate })
</script>

<template>
  <div role="group" :aria-labelledby="headingId" class="mode-otel-host-name-template-field">
    <CmkHeading :id="headingId" type="h4">{{ _t('Host names') }}</CmkHeading>
    <CmkParagraph>{{
      _t(
        'Choose how Checkmk names the hosts it creates from the telemetry data. To have the data land on hosts you already monitor, use the same host names as those hosts. You can change the host names later in the Dynamic host management connection.'
      )
    }}</CmkParagraph>
    <div class="mode-otel-host-name-template-field__input">
      <div class="mode-otel-host-name-template-field__label">
        <CmkLabel :for="inputId">{{ _t('Host name template') }} <CmkLabelRequired /></CmkLabel>
        <CmkHelpText
          :aria-label="_t('How are host names computed from the template?')"
          :help="
            _t(
              'Combine free text and attribute macros: $RESOURCE_ATTR.KEY$, $SCOPE_ATTR.KEY$ and $DATA_POINT_ATTR.KEY$, with KEY being the attribute key. Each macro is replaced by the value of that resource, scope or data point attribute. Example: deployment_$RESOURCE_ATTR.k8s.namespace.name$_$RESOURCE_ATTR.k8s.deployment.name$ results in deployment_production_nginx. Each unique combination of the referenced attribute values maps to one host, which is created if it does not exist yet. Data points missing a referenced attribute are excluded. Characters not allowed in host names are replaced with underscores, so different combinations can result in the same host name; then only one of them is monitored.'
            )
          "
        />
      </div>
      <CmkInput
        :id="inputId"
        v-model="hostNameTemplate"
        type="text"
        field-size="large"
        :placeholder="DEFAULT_HOST_NAME_TEMPLATE"
        :external-errors="errors"
        aria-required="true"
      />
    </div>
  </div>
</template>

<style scoped>
.mode-otel-host-name-template-field {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-5);
}

.mode-otel-host-name-template-field__input {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
}

.mode-otel-host-name-template-field__label {
  display: flex;
  align-items: center;
  gap: var(--spacing-half);
}
</style>
