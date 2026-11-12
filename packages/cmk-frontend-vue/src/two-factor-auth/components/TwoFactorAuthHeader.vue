<!--
Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import iconUrl from 'cmk-ui-library/themes/facelift/images/checkmk_logo.svg'

import type { AuthMode } from '../twoFactorAuth'
import TwoFactorAuthInstruction from './TwoFactorAuthInstruction.vue'

defineProps<{
  currentMode: AuthMode
}>()

const { _t } = usei18n()
const icon = iconUrl
</script>

<template>
  <div class="two-factor-auth-header">
    <a href="https://checkmk.com/">
      <img :src="icon" width="150" />
    </a>
    <CmkHeading type="h1">{{ _t('Two-factor authentication') }}</CmkHeading>
    <div class="two-factor-auth-header__description">
      <TwoFactorAuthInstruction :current-mode="currentMode" />
    </div>
  </div>
</template>

<style scoped>
.two-factor-auth-header {
  display: flex;
  flex-direction: column;
  gap: var(--spacing);
  text-align: left;
}

.two-factor-auth-header__logo {
  display: flex;
  align-items: center;
  gap: var(--spacing);
  padding-bottom: var(--dimension-10);
}

.two-factor-auth-header__logo-text {
  font-size: var(--dimension-8);
  font-weight: 500;
  color: var(--success);
  letter-spacing: -0.5px;
}

.two-factor-auth-header__description {
  padding-top: var(--dimension-5);
}
</style>
