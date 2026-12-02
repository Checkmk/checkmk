<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkCheckbox from 'cmk-ui-library/components/user-input/CmkCheckbox.vue'
import usei18n from 'cmk-ui-library/lib/i18n'

const { _t } = usei18n()

// The services Checkmk creates from the hosts' telemetry data. Saved as a rule of the rule
// set "Enable/disable sections (Telemetry)"; Azure services are not offered here and switched
// off by that rule.
const generic = defineModel<boolean>('generic', { required: true })
const red = defineModel<boolean>('red', { required: true })
</script>

<template>
  <div
    role="group"
    :aria-label="_t('Telemetry services')"
    class="mode-otel-choose-telemetry-services"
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
</template>

<style scoped>
.mode-otel-choose-telemetry-services {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
}
</style>
