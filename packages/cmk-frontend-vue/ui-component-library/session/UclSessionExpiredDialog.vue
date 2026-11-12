<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script lang="ts">
import { type PanelConfig } from '@ucl/_ucl/components/detail-page'
import { listOptions } from '@ucl/_ucl/types/prop-panel'
import type { TwoFactorAuth } from 'cmk-shared-typing/typescript/two_factor_auth'

import type {
  ReloginOutcome,
  SamlConnection,
  SamlRelogin,
  SamlReloginOutcome,
  SecondFactorCodeMethod,
  SecondFactorOutcome,
  SecondFactorVerification
} from '@/login/types'

import codeExample from './UclSessionExpiredDialog.vue?raw'

export const a11yData = [
  {
    keys: ['Tab', 'Shift+Tab'],
    description: 'Moves between the username, the password and the buttons of the dialog.'
  },
  {
    keys: ['Enter'],
    description: 'In the login form, submits the username and password.'
  },
  {
    keys: ['Escape'],
    description:
      'Does not close the dialog, as neither does a click next to it: the dialog closes only by its buttons, so a stray key or click does not drop the login.'
  }
]

type SamlSetup = 'none' | 'one' | 'two'

type SecondFactorSetup = 'none' | 'totp' | 'backup' | 'security_key' | 'all'

export const panelConfig = {
  samlSetup: {
    type: 'list' as const,
    title: 'SAML connections',
    options: listOptions<SamlSetup>({
      none: 'None',
      one: 'One',
      two: 'Two'
    }),
    initialState: 'one' as SamlSetup,
    help: 'The SAML connections configured for the site, each offered as a login button like on the login page.'
  },
  samlFails: {
    type: 'boolean' as const,
    title: 'Simulate SAML failure',
    initialState: false,
    help: 'The identity provider rejects the login, as with a user not allowed to log in.'
  },
  secondFactor: {
    type: 'list' as const,
    title: 'Second factor',
    options: listOptions<SecondFactorSetup>({
      none: 'None',
      totp: 'Authenticator app',
      backup: 'Backup codes',
      security_key: 'Security key',
      all: 'All methods'
    }),
    initialState: 'none' as SecondFactorSetup,
    help: 'The second factor cmkadmin has to give after the password. The authenticator code 123456 and the backup code backup-1234 are accepted; the security key answers after the delay.'
  },
  requestFails: {
    type: 'boolean' as const,
    title: 'Simulate request failure',
    initialState: false,
    help: 'The login request fails as if Checkmk could not be reached. Otherwise only cmkadmin / cmk logs in, any other credentials are rejected.'
  },
  needsLoginPage: {
    type: 'boolean' as const,
    title: 'Simulate further login steps',
    initialState: false,
    help: 'Valid credentials need a step the dialog cannot show, such as a second factor or a password change, so the dialog sends the user to the login page.'
  },
  delay: {
    type: 'number' as const,
    title: 'Login delay (ms)',
    initialState: 800,
    help: 'How long the simulated login takes, to show the running state of the button.'
  },
  username: {
    type: 'string' as const,
    title: 'Prefilled username',
    initialState: 'cmkadmin',
    help: 'The user of the expired session, prefilled into the form.'
  }
} satisfies PanelConfig
</script>

<script setup lang="ts">
import {
  UclDetailPageAccessibility,
  UclDetailPageCodeExample,
  UclDetailPageComponent,
  UclDetailPageHeader,
  UclDetailPageLayout,
  UclPropertiesPanel
} from '@ucl/_ucl/components/detail-page'
import type { InferPanelState } from '@ucl/_ucl/types/prop-panel'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import { computed, ref } from 'vue'

import SessionExpiredDialog from '@/session-expired/SessionExpiredDialog.vue'

defineProps<{ screenshotMode: boolean }>()

const propState = ref(
  Object.fromEntries(
    Object.entries(panelConfig).map(([key, def]) => [key, def.initialState])
  ) as InferPanelState<typeof panelConfig>
)

const open = ref(false)
const events = ref<string[]>([])

function log(event: string): void {
  events.value = [`${new Date().toLocaleTimeString()} ${event}`, ...events.value].slice(0, 8)
}

const VALID_CREDENTIALS = { username: 'cmkadmin', password: 'cmk' }

const SAML_CONNECTIONS: Record<SamlSetup, SamlConnection[]> = {
  none: [],
  one: [{ id: 'azure', name: 'Microsoft Entra ID' }],
  two: [
    { id: 'azure', name: 'Microsoft Entra ID' },
    { id: 'okta', name: 'Okta' }
  ]
}

async function samlLogin(connection: SamlConnection): Promise<SamlReloginOutcome> {
  await new Promise((resolve) => setTimeout(resolve, Math.max(0, propState.value.delay)))
  const outcome: SamlReloginOutcome = propState.value.samlFails
    ? { status: 'failed', message: 'The user is not allowed to log in.' }
    : { status: 'success' }
  log(`login with ${connection.name}: ${outcome.status}`)
  return outcome
}

const saml = computed<SamlRelogin | undefined>(() => {
  const connections = SAML_CONNECTIONS[propState.value.samlSetup]
  return connections.length > 0 ? { connections, login: samlLogin } : undefined
})

const SECOND_FACTOR_METHODS: Record<SecondFactorSetup, TwoFactorAuth | null> = {
  none: null,
  totp: { totp_credentials: true, webauthn_credentials: false, backup_codes: false },
  backup: { totp_credentials: false, webauthn_credentials: false, backup_codes: true },
  security_key: { totp_credentials: false, webauthn_credentials: true, backup_codes: false },
  all: { totp_credentials: true, webauthn_credentials: true, backup_codes: true }
}

const VALID_CODES: Record<SecondFactorCodeMethod, string> = {
  totp_credentials: '123456',
  backup_codes: 'backup-1234'
}

function delay(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, Math.max(0, propState.value.delay)))
}

function outcomeOf(username: string, password: string): ReloginOutcome {
  if (propState.value.requestFails) {
    return { status: 'failed' }
  }
  if (username !== VALID_CREDENTIALS.username || password !== VALID_CREDENTIALS.password) {
    return { status: 'invalid_credentials' }
  }
  const methods = SECOND_FACTOR_METHODS[propState.value.secondFactor]
  if (methods) {
    return { status: 'second_factor', methods }
  }
  return { status: propState.value.needsLoginPage ? 'needs_login_page' : 'success' }
}

async function relogin(username: string, password: string): Promise<ReloginOutcome> {
  await delay()
  const outcome = outcomeOf(username, password)
  log(`login as "${username}": ${outcome.status}`)
  return outcome
}

const secondFactor: SecondFactorVerification = {
  async verifyCode(method, code): Promise<SecondFactorOutcome> {
    await delay()
    const outcome: SecondFactorOutcome = propState.value.requestFails
      ? { status: 'failed', message: 'Checkmk could not be reached.' }
      : code === VALID_CODES[method]
        ? { status: 'success' }
        : { status: 'invalid_code' }
    log(`second factor ${method}: ${outcome.status}`)
    return outcome
  },
  async verifySecurityKey(): Promise<SecondFactorOutcome> {
    await delay()
    const outcome: SecondFactorOutcome = propState.value.requestFails
      ? { status: 'failed', message: 'The security key did not answer.' }
      : { status: 'success' }
    log(`second factor security key: ${outcome.status}`)
    return outcome
  }
}

function expireSession(): void {
  open.value = true
  log('session expired')
}

function close(): void {
  open.value = false
  log('closed, stayed on page')
}

function reload(): void {
  open.value = false
  log('reload requested (not performed in the playground)')
}
</script>

<template>
  <UclDetailPageLayout>
    <UclDetailPageHeader>Session expired dialog</UclDetailPageHeader>

    <UclDetailPageComponent>
      <div class="ucl-session-expired-dialog__stack">
        <CmkButton variant="primary" @click="expireSession">Simulate an expired session</CmkButton>

        <ol class="ucl-session-expired-dialog__events">
          <li v-for="event in events" :key="event">{{ event }}</li>
        </ol>
      </div>

      <SessionExpiredDialog
        :open="open"
        :username="propState.username"
        :relogin="relogin"
        :saml="saml"
        :second-factor="secondFactor"
        @close="close"
        @reload="reload"
      />

      <template #properties>
        <UclPropertiesPanel v-model="propState" :config="panelConfig" />
      </template>
    </UclDetailPageComponent>

    <UclDetailPageCodeExample :code="codeExample" />

    <UclDetailPageAccessibility :data="a11yData" />
  </UclDetailPageLayout>
</template>

<style scoped>
.ucl-session-expired-dialog__stack {
  display: flex;
  flex-direction: column;
  align-items: start;
  gap: var(--dimension-4);
}

.ucl-session-expired-dialog__events {
  margin: 0;
  padding-left: var(--dimension-6);
  font-family: monospace;
  opacity: 0.8;
}
</style>
