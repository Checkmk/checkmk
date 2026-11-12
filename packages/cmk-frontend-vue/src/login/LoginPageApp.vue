<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { LoginPage } from 'cmk-shared-typing/typescript/login_page'
import { computed, onMounted } from 'vue'

import LoginForm from './LoginForm.vue'
import { LoginClient } from './loginClient'
import type { SamlRelogin } from './types'

const props = defineProps<LoginPage>()

const USERNAME_INPUT_ID = 'input_user'

const client = new LoginClient(window.location, props.origtarget)

const saml = computed<SamlRelogin | undefined>(() =>
  props.saml_connections.length > 0
    ? {
        connections: props.saml_connections,
        login: (connection) => client.loginWithSaml(connection)
      }
    : undefined
)

onMounted(() => {
  document.getElementById(USERNAME_INPUT_ID)?.focus()
})
</script>

<template>
  <LoginForm
    :login="(username, password) => client.loginAndContinue(username, password)"
    :saml="saml"
    :username-input-id="USERNAME_INPUT_ID"
    password-input-id="input_pass"
    submit-button-id="_login"
    :server-error="error"
    @logged-in="client.continue()"
  />
</template>
