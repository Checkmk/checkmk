<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import CmkPopup from 'cmk-ui-library/components/CmkPopup.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { DialogTitle } from 'reka-ui'
import { computed, ref, watch } from 'vue'

import LoginForm from '@/login/LoginForm.vue'
import type { ReloginAttempt, SamlRelogin, SecondFactorVerification } from '@/login/types'

const props = withDefaults(
  defineProps<{
    open: boolean
    relogin: ReloginAttempt
    username?: string | undefined
    saml?: SamlRelogin | undefined
    secondFactor?: SecondFactorVerification | undefined
    passwordLogin?: boolean
  }>(),
  { username: undefined, saml: undefined, secondFactor: undefined, passwordLogin: true }
)

const emit = defineEmits<{
  close: []
  reload: []
  loggedIn: []
  openLoginPage: []
}>()

const { _t } = usei18n()

const busy = ref(false)
const loggedIn = ref(false)
const attempt = ref(0)

watch(
  () => props.open,
  (isOpen) => {
    busy.value = false
    if (isOpen) {
      loggedIn.value = false
      attempt.value += 1
    }
  }
)

function onLoggedIn(loggedInAs: string | undefined): void {
  if (loggedInAs !== undefined && props.username !== undefined && loggedInAs !== props.username) {
    emit('reload')
    return
  }
  loggedIn.value = true
  emit('loggedIn')
}

const introText = computed(() =>
  loggedIn.value
    ? _t(
        'If you close this dialog instead, the page keeps showing what it showed before. It may be outdated, and the page cannot save changes until you reload it.'
      )
    : _t(
        'Your session has expired, so the data on this page may be outdated. Log in again and reload the page to continue working, or close this dialog to stay on the page.'
      )
)
</script>

<template>
  <CmkPopup :open="open">
    <CmkMultitoneIcon
      class="session-expired-dialog__icon"
      name="waiting"
      primary-color="success"
      size="xxxlarge"
    />
    <DialogTitle>
      <CmkHeading type="h2" class="session-expired-dialog__title">
        {{ _t('Session expired') }}
      </CmkHeading>
    </DialogTitle>

    <div class="session-expired-dialog__body">
      <CmkParagraph class="session-expired-dialog__intro">{{ introText }}</CmkParagraph>

      <LoginForm
        :key="attempt"
        v-model:busy="busy"
        :login="relogin"
        :username="username"
        :saml="saml"
        :second-factor="secondFactor"
        :password-login="passwordLogin"
        @logged-in="onLoggedIn"
        @open-login-page="emit('openLoginPage')"
      >
        <template #logged-in>
          <template v-if="loggedIn">
            <CmkAlert
              class="session-expired-dialog__feedback"
              variant="success"
              :heading="_t('You are logged in again')"
              :text="_t('Reload the page to see current data and continue working.')"
            />
            <CmkButton
              class="session-expired-dialog__reload"
              type="button"
              variant="success"
              @click="emit('reload')"
            >
              {{ _t('Reload page') }}
            </CmkButton>
          </template>
        </template>
      </LoginForm>

      <CmkButton
        class="session-expired-dialog__close"
        type="button"
        variant="text"
        @click="emit('close')"
      >
        {{ _t('Close and stay on page') }}
      </CmkButton>
    </div>
  </CmkPopup>
</template>

<style scoped>
.session-expired-dialog__icon,
.session-expired-dialog__title {
  margin-bottom: var(--dimension-8);
}

.session-expired-dialog__body {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-5);
  width: min(560px, 80vw);
  text-align: left;
}

.session-expired-dialog__intro {
  margin-bottom: var(--dimension-4);
  text-align: center;
}

.session-expired-dialog__feedback {
  width: 100%;
  box-sizing: border-box;
}

.session-expired-dialog__reload {
  justify-content: center;
  width: 100%;
}

.session-expired-dialog__close {
  align-self: center;
}
</style>
