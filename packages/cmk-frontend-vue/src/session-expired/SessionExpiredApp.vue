<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { SessionExpired } from 'cmk-shared-typing/typescript/session_expired'
import { StaleSession } from 'cmk-ui-library/lib/staleSession'
import { computed, onBeforeUnmount, ref } from 'vue'

import { LoginClient } from '@/login/loginClient'
import type { SamlRelogin } from '@/login/types'

import SessionExpiredDialog from './SessionExpiredDialog.vue'

const props = defineProps<SessionExpired>()

const session = new LoginClient()
const open = ref(false)

const saml = computed<SamlRelogin | undefined>(() =>
  props.saml_connections.length > 0
    ? {
        connections: props.saml_connections,
        login: (connection) => session.loginWithSaml(connection)
      }
    : undefined
)

const stopListening = StaleSession.onExpired(() => {
  open.value = true
})

onBeforeUnmount(stopListening)

function close(): void {
  open.value = false
}

function reload(): void {
  session.reload()
}
</script>

<template>
  <SessionExpiredDialog
    :open="open"
    :username="username"
    :relogin="(name, password) => session.login(name, password)"
    :saml="saml"
    :second-factor="session"
    :password-login="password_login"
    @close="close"
    @reload="reload"
    @open-login-page="session.openLoginPage()"
    @logged-in="StaleSession.reset()"
  />
</template>
