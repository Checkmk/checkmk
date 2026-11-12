<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import type { AuthMode } from '../twoFactorAuth'

const props = defineProps<{
  currentMode: AuthMode
}>()

const { _t } = usei18n()

const instruction = computed(() => {
  switch (props.currentMode) {
    case 'multipleEnabled':
      return _t(
        'You have multiple methods enabled. Please select the security method you want to use to log in.'
      )
    case 'totp_credentials':
      return _t('Enter the six-digit code from your authenticator app to log in.')
    case 'backup_codes':
      return _t('Use one of your backup codes to sign in.')
    case 'webauthn_credentials':
    default:
      return _t("Please follow your browser's instructions for authentication.")
  }
})
</script>

<template>
  <CmkParagraph>
    {{ instruction }}
  </CmkParagraph>
</template>
