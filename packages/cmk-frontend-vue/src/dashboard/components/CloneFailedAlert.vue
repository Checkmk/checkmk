<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import usei18n from '@/lib/i18n'

import CmkAlertBox from '@/components/CmkAlertBox.vue'

const { _t } = usei18n()

defineProps<{
  // Translated by the server, which names what it refused.
  reason: string
}>()
</script>

<template>
  <div class="db-clone-failed-alert">
    <CmkAlertBox variant="error" :heading="_t('Dashboard not cloned')">{{ reason }}</CmkAlertBox>
  </div>
</template>

<style scoped>
.db-clone-failed-alert {
  padding-left: var(--dimension-4);
  padding-right: var(--dimension-4);
}
</style>
