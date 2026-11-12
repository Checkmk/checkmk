<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { TwoFactorAuth } from 'cmk-shared-typing/typescript/two_factor_auth'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { computed, nextTick, onMounted, ref } from 'vue'

import OtpInput from '@/otp-input/OtpInput.vue'
import TwoFactorAuthBackupInput from '@/two-factor-auth/components/TwoFactorAuthBackupInput.vue'
import TwoFactorAuthInstruction from '@/two-factor-auth/components/TwoFactorAuthInstruction.vue'
import TwoFactorAuthLinks from '@/two-factor-auth/components/TwoFactorAuthLinks.vue'
import TwoFactorEnabledMethods from '@/two-factor-auth/components/TwoFactorEnabledMethods.vue'
import type { AuthMode } from '@/two-factor-auth/twoFactorAuth'
import {
  type TwoFactorAuthFailure,
  useTwoFactorAuthMode
} from '@/two-factor-auth/useTwoFactorAuthMode'

import type { SecondFactorOutcome, SecondFactorVerification } from './types'

const props = defineProps<{
  methods: TwoFactorAuth
  verification: SecondFactorVerification
}>()

const emit = defineEmits<{
  verified: []
}>()

const busy = defineModel<boolean>('busy', { default: false })

const { _t } = usei18n()

const { mode, invalidCodeFailure, authenticationFailure } = useTwoFactorAuthMode(props.methods)
const otpCode = ref('')
const backupCode = ref('')
const failure = ref<TwoFactorAuthFailure | null>(null)

const otpInput = ref<{ focus: () => void } | null>(null)
const backupInput = ref<{ focus: () => void } | null>(null)

const code = computed(() => (mode.value === 'totp_credentials' ? otpCode.value : backupCode.value))

const canSubmit = computed(
  () =>
    !busy.value &&
    ((mode.value === 'totp_credentials' && otpCode.value.length === 6) ||
      (mode.value === 'backup_codes' && backupCode.value.length > 0))
)

async function settle(outcome: Promise<SecondFactorOutcome>): Promise<void> {
  busy.value = true
  failure.value = null
  let result: SecondFactorOutcome | null = null
  try {
    result = await outcome
  } catch {
    result = null
  } finally {
    busy.value = false
  }
  if (result?.status === 'success') {
    emit('verified')
    return
  }
  failure.value =
    result?.status === 'invalid_code'
      ? invalidCodeFailure()
      : authenticationFailure(result?.message as TranslatedString | undefined)
  otpCode.value = ''
  backupCode.value = ''
  await focusInput()
}

async function submit(): Promise<void> {
  if (!canSubmit.value || (mode.value !== 'totp_credentials' && mode.value !== 'backup_codes')) {
    return
  }
  await settle(props.verification.verifyCode(mode.value, code.value))
}

async function focusInput(): Promise<void> {
  await nextTick()
  if (mode.value === 'totp_credentials') {
    otpInput.value?.focus()
  } else if (mode.value === 'backup_codes') {
    backupInput.value?.focus()
  }
}

async function switchMode(next: AuthMode): Promise<void> {
  mode.value = next
  failure.value = null
  if (next === 'webauthn_credentials') {
    await settle(props.verification.verifySecurityKey())
  } else {
    await focusInput()
  }
}

onMounted(async () => {
  if (mode.value === 'webauthn_credentials') {
    await settle(props.verification.verifySecurityKey())
  } else {
    await focusInput()
  }
})
</script>

<template>
  <div class="login-second-factor-step">
    <TwoFactorAuthInstruction class="login-second-factor-step__instruction" :current-mode="mode" />

    <CmkAlert
      v-if="failure"
      class="login-second-factor-step__feedback"
      variant="error"
      :heading="failure.heading"
      :text="failure.text"
    />

    <TwoFactorEnabledMethods
      v-if="mode === 'multipleEnabled'"
      :enabled-methods="methods"
      @switch-mode="switchMode"
    />

    <OtpInput
      v-if="mode === 'totp_credentials'"
      ref="otpInput"
      v-model="otpCode"
      :disabled="busy"
      :error="failure !== null"
      @submit="submit"
    />

    <TwoFactorAuthBackupInput
      v-if="mode === 'backup_codes'"
      ref="backupInput"
      v-model="backupCode"
      class="login-second-factor-step__backup"
      :disabled="busy"
      :error="failure !== null"
    />

    <CmkButton
      v-if="mode === 'totp_credentials' || mode === 'backup_codes'"
      class="login-second-factor-step__submit"
      type="button"
      variant="success"
      :disabled="!canSubmit"
      :running="busy"
      @click="submit"
    >
      {{ busy ? _t('Verifying...') : _t('Submit') }}
    </CmkButton>

    <CmkButton
      v-if="mode === 'webauthn_credentials' && failure !== null"
      class="login-second-factor-step__submit"
      type="button"
      variant="success"
      :disabled="busy"
      @click="switchMode('webauthn_credentials')"
    >
      {{ _t('Try again') }}
    </CmkButton>

    <TwoFactorAuthLinks
      v-if="mode !== 'multipleEnabled'"
      :current-mode="mode"
      :enabled-methods="methods"
      @switch-mode="switchMode"
    />
  </div>
</template>

<style scoped>
.login-second-factor-step {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--dimension-5);
  width: 100%;
}

.login-second-factor-step__instruction {
  text-align: center;
}

.login-second-factor-step__feedback,
.login-second-factor-step__backup,
.login-second-factor-step__submit {
  width: 100%;
  box-sizing: border-box;
}

.login-second-factor-step__submit {
  justify-content: center;
}
</style>
