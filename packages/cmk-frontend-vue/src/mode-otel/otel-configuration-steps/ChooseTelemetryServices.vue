<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import CmkCheckbox from 'cmk-ui-library/components/user-input/CmkCheckbox.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import useId from 'cmk-ui-library/lib/useId'
import { useTemplateRef } from 'vue'

import HostNameTemplateField from './HostNameTemplateField.vue'

const { _t } = usei18n()

const servicesHeadingId = useId()

const hostNameTemplate = defineModel<string>('hostNameTemplate', { required: true })
// The services Checkmk creates from the hosts' telemetry data. Saved as a rule of the rule
// set "Enable/disable sections (Telemetry)"; Azure services are not offered here and switched
// off by that rule.
const generic = defineModel<boolean>('generic', { required: true })
const red = defineModel<boolean>('red', { required: true })

const hostNameTemplateRef =
  useTemplateRef<InstanceType<typeof HostNameTemplateField>>('hostNameTemplateField')

async function validate(): Promise<boolean> {
  return (await hostNameTemplateRef.value?.validate()) ?? false
}

defineExpose({ validate })
</script>

<template>
  <div class="mode-otel-choose-telemetry-services">
    <HostNameTemplateField ref="hostNameTemplateField" v-model="hostNameTemplate" />
    <div class="mode-otel-choose-telemetry-services__section">
      <CmkHeading :id="servicesHeadingId" type="h4">{{ _t('Telemetry services') }}</CmkHeading>
      <CmkParagraph>{{
        _t(
          'Choose the services Checkmk creates from the telemetry data of the hosts. The choice applies to all hosts in the Telemetry folder. You can change this later in the rule set "Enable/disable sections (Telemetry)". Custom services are not affected.'
        )
      }}</CmkParagraph>
      <div
        role="group"
        :aria-labelledby="servicesHeadingId"
        class="mode-otel-choose-telemetry-services__services"
      >
        <CmkCheckbox
          v-model="generic"
          :label="_t('Generic services')"
          :help="
            _t(
              'One service \'Metric <i>name</i>\' for each metric a host receives, whatever its source. They also cover the metrics that other services monitor.'
            )
          "
        />
        <CmkCheckbox
          v-model="red"
          :label="_t('RED services')"
          :help="
            _t(
              'The request rate, error rate and latency of a host\'s HTTP and RPC servers and of its traces, computed from the metrics http.server.request.duration, rpc.server.duration and traces.span.metrics.duration.'
            )
          "
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.mode-otel-choose-telemetry-services {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-8);
}

.mode-otel-choose-telemetry-services__section {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-5);
}

.mode-otel-choose-telemetry-services__services {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-5);
}
</style>
