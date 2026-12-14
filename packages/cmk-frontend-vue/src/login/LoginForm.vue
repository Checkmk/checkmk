<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkLabel from 'cmk-ui-library/components/CmkLabel.vue'
import CmkInput from 'cmk-ui-library/components/user-input/CmkInput.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import useId from 'cmk-ui-library/lib/useId'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import SecondFactorStep from './SecondFactorStep.vue'
import type {
  ReloginAttempt,
  ReloginOutcome,
  SamlConnection,
  SamlRelogin,
  SamlReloginOutcome,
  SecondFactorVerification
} from './types'

const props = withDefaults(
  defineProps<{
    login: ReloginAttempt
    username?: string | undefined
    saml?: SamlRelogin | undefined
    secondFactor?: SecondFactorVerification | undefined
    passwordLogin?: boolean
    usernameInputId?: string | undefined
    passwordInputId?: string | undefined
    submitButtonId?: string | undefined
    serverError?: string | undefined
  }>(),
  {
    username: undefined,
    saml: undefined,
    secondFactor: undefined,
    passwordLogin: true,
    usernameInputId: undefined,
    passwordInputId: undefined,
    submitButtonId: undefined,
    serverError: undefined
  }
)

const emit = defineEmits<{
  loggedIn: [username: string | undefined]
  openLoginPage: []
}>()

const busy = defineModel<boolean>('busy', { default: false })

const { _t } = usei18n()

const generatedUsernameId = useId()
const generatedPasswordId = useId()
const errorId = useId()

const usernameId = computed(() => props.usernameInputId ?? generatedUsernameId)
const passwordId = computed(() => props.passwordInputId ?? generatedPasswordId)

const username = ref(props.username ?? '')
const password = ref('')
const outcome = ref<ReloginOutcome | null>(null)
const samlFailure = ref<{ connection: SamlConnection; message: string } | null>(null)
const runningSaml = ref<SamlConnection | null>(null)
const passwordInput = ref<{ focus: (options?: FocusOptions) => void } | null>(null)

let unmounted = false

onBeforeUnmount(() => {
  unmounted = true
})

const loggedIn = computed(() => outcome.value?.status === 'success')

const loggedInAs = ref<string | undefined>(undefined)

watch(loggedIn, (isLoggedIn) => {
  if (isLoggedIn) {
    emit('loggedIn', loggedInAs.value)
  }
})

const credentialsRejected = computed(() => outcome.value?.status === 'invalid_credentials')

const furtherStepsUrl = computed(() =>
  outcome.value?.status === 'further_steps' ? outcome.value.url : null
)

const secondFactorMethods = computed(() =>
  outcome.value?.status === 'second_factor' && props.secondFactor ? outcome.value.methods : null
)

const needsLoginPage = computed(
  () =>
    outcome.value?.status === 'needs_login_page' ||
    (outcome.value?.status === 'second_factor' && !props.secondFactor)
)

const samlConnections = computed(() => props.saml?.connections ?? [])

const error = computed<{ heading: TranslatedString; text: TranslatedString } | null>(() => {
  if (samlFailure.value) {
    return {
      heading: _t('Login with %{connection} failed', {
        connection: samlFailure.value.connection.name
      }),
      text: _t('%{message} Please contact your administrator.', {
        message: samlFailure.value.message
      })
    }
  }
  if (outcome.value === null && props.serverError !== undefined) {
    return { heading: _t('Login failed'), text: untranslated(props.serverError) }
  }
  switch (outcome.value?.status) {
    case 'invalid_credentials':
      return {
        heading: _t('Login failed'),
        text:
          outcome.value.message === undefined
            ? _t('Incorrect username or password. Please try again.')
            : untranslated(outcome.value.message)
      }
    case 'failed':
      return {
        heading: _t('Login failed'),
        text: _t('Checkmk could not be reached. Try again, or reload the page.')
      }
    default:
      return null
  }
})

const canSubmit = computed(
  () => !busy.value && username.value.trim() !== '' && password.value !== ''
)

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return
  }
  busy.value = true
  samlFailure.value = null
  let result: ReloginOutcome
  try {
    loggedInAs.value = username.value.trim()
    result = await props.login(loggedInAs.value, password.value)
  } catch {
    result = { status: 'failed' }
  }
  if (unmounted) {
    return
  }
  outcome.value = result
  busy.value = false
  password.value = ''
  if (result.status === 'invalid_credentials' || result.status === 'failed') {
    await nextTick()
    passwordInput.value?.focus()
  }
}

async function loginWithSaml(connection: SamlConnection): Promise<void> {
  if (!props.saml || busy.value) {
    return
  }
  busy.value = true
  runningSaml.value = connection
  outcome.value = null
  samlFailure.value = null
  let result: SamlReloginOutcome
  try {
    result = await props.saml.login(connection)
  } catch {
    result = { status: 'failed', message: _t('The identity provider could not be reached.') }
  }
  if (unmounted) {
    return
  }
  busy.value = false
  runningSaml.value = null
  if (result.status === 'success') {
    outcome.value = { status: 'success' }
  } else {
    samlFailure.value = { connection, message: result.message }
  }
}
</script>

<template>
  <form class="login-form" @submit.prevent="submit">
    <slot v-if="loggedIn" name="logged-in" />

    <template v-else-if="furtherStepsUrl">
      <CmkAlert
        class="login-form__feedback"
        variant="info"
        :heading="_t('Further steps are required to log in')"
        :text="
          _t(
            'Checkmk asks you to change your password or to set up two-factor authentication before you continue.'
          )
        "
      />
      <CmkButton class="login-form__button" variant="success" :href="furtherStepsUrl">
        {{ _t('Continue') }}
      </CmkButton>
    </template>

    <template v-else-if="needsLoginPage">
      <CmkAlert
        class="login-form__feedback"
        variant="info"
        :heading="_t('Further steps required')"
        :text="
          _t(
            'Your login needs a step that this dialog cannot show, such as a second factor or a new password. Continue on the login page.'
          )
        "
      />
      <CmkButton
        class="login-form__button"
        type="button"
        variant="success"
        @click="emit('openLoginPage')"
      >
        {{ _t('Go to login page') }}
      </CmkButton>
    </template>

    <SecondFactorStep
      v-else-if="secondFactorMethods && secondFactor"
      v-model:busy="busy"
      :methods="secondFactorMethods"
      :verification="secondFactor"
      @verified="outcome = { status: 'success' }"
    />

    <template v-else>
      <CmkAlert
        v-if="error"
        :id="errorId"
        class="login-form__feedback"
        variant="error"
        :heading="error.heading"
        :text="error.text"
      />
      <template v-if="samlConnections.length > 0">
        <CmkButton
          v-for="(connection, index) in samlConnections"
          :key="connection.id"
          class="login-form__button"
          type="button"
          :variant="index === 0 ? 'success' : 'optional'"
          :disabled="busy"
          :running="runningSaml?.id === connection.id"
          @click="loginWithSaml(connection)"
        >
          {{ _t('Login with %{connection}', { connection: connection.name }) }}
        </CmkButton>
        <div v-if="passwordLogin" class="login-form__separator">
          <span>{{ _t('or') }}</span>
        </div>
      </template>

      <CmkButton
        v-if="!passwordLogin"
        class="login-form__button"
        type="button"
        :variant="samlConnections.length > 0 ? 'optional' : 'success'"
        @click="emit('openLoginPage')"
      >
        {{ _t('Log in again') }}
      </CmkButton>

      <template v-if="passwordLogin">
        <div class="login-form__fields">
          <CmkLabel :for="usernameId">{{ _t('Username:') }}</CmkLabel>
          <CmkInput
            :id="usernameId"
            v-model="username"
            autocomplete="username"
            name="_username"
            :disabled="busy"
            :described-by="error ? errorId : undefined"
            :class="{ 'login-form__input--rejected': credentialsRejected }"
          />
          <CmkLabel :for="passwordId">{{ _t('Password:') }}</CmkLabel>
          <CmkInput
            :id="passwordId"
            ref="passwordInput"
            v-model="password"
            type="password"
            autocomplete="current-password"
            name="_password"
            :disabled="busy"
            :described-by="error ? errorId : undefined"
            :class="{ 'login-form__input--rejected': credentialsRejected }"
          />
        </div>

        <CmkButton
          :id="submitButtonId"
          class="login-form__button"
          type="submit"
          :variant="samlConnections.length > 0 ? 'optional' : 'success'"
          :disabled="!canSubmit"
          :running="busy && runningSaml === null"
          @click="submit"
        >
          {{ busy && runningSaml === null ? _t('Logging in...') : _t('Login') }}
        </CmkButton>
      </template>
    </template>
  </form>
</template>

<style scoped>
.login-form {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--dimension-5);
  align-self: center;
  width: 100%;
  max-width: 440px;
  padding: var(--dimension-7) var(--dimension-9);
  box-sizing: border-box;
  background: var(--ux-theme-2);
  border-radius: 8px;
  text-align: left;
}

.login-form__fields {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: center;
  gap: var(--dimension-5) var(--dimension-7);
  width: 100%;
}

/* stylelint-disable-next-line selector-pseudo-class-no-unknown */
.login-form__fields :deep(input) {
  box-sizing: border-box;
  width: 100%;
  height: 30px;
  padding: 0 var(--dimension-4);
}

.login-form__button {
  justify-content: center;
  width: 100%;
}

.login-form__feedback {
  width: 100%;
  box-sizing: border-box;
}

.login-form__separator {
  display: flex;
  align-items: center;
  gap: var(--dimension-4);
  width: 100%;
  color: var(--font-color-dimmed);

  &::before,
  &::after {
    content: '';
    flex: 1;
    border-top: 1px solid var(--ux-theme-6);
  }
}

/* stylelint-disable-next-line selector-pseudo-class-no-unknown */
.login-form__fields :deep(input.login-form__input--rejected) {
  border: 1px solid var(--status-border-color-error);
}
</style>
