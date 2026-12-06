<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import type {
  DataBackendImpliedChangesAcceptance,
  DataBackendSettings
} from 'cmk-shared-typing/typescript/vue_formspec_components'
import client, { unwrap } from 'cmk-ui-library/lib/rest-api-client/client'
import { computed, nextTick, onBeforeUnmount, onMounted, useTemplateRef, watch } from 'vue'

import FormDictionary from '@/form/private/forms/FormDictionary/FormDictionary.vue'
import { type ValidationMessages, useValidation } from '@/form/private/validation'

import CentralConnectionTest from './CentralConnectionTest.vue'
import ImpliedChangesAcceptance from './ImpliedChangesAcceptance.vue'
import {
  ADDRESS_SEEN_BY_CENTRAL,
  IMPLIED_CHANGES_ACCEPTANCE,
  acceptanceAfterAnswer,
  centrallyLocatedFeatures,
  dictionaryOf,
  editedValue,
  locatesAFeatureCentrally
} from './settings'

const ASKING_DELAY_MS = 300

const props = defineProps<{
  spec: DataBackendSettings
  backendValidation: ValidationMessages
}>()

const data = defineModel<Record<string, unknown>>('data', { required: true })

const impliedChangesBox = useTemplateRef('impliedChangesBox')
const settingsContainer = useTemplateRef('settingsContainer')

// FormDictionary fixes its elements on mount, so the address needs its own
const settings = computed(() =>
  dictionaryOf(props.spec, (name) => name !== ADDRESS_SEEN_BY_CENTRAL)
)
const address = computed(() => dictionaryOf(props.spec, (name) => name === ADDRESS_SEEN_BY_CENTRAL))
const showAddress = computed(() => locatesAFeatureCentrally(props.spec, data.value))

const remoteSettings = computed(() => {
  const enteredAddress = data.value[ADDRESS_SEEN_BY_CENTRAL] as string | undefined
  return {
    centrally_located_features: centrallyLocatedFeatures(props.spec, data.value) as Array<
      components['schemas']['FeatureName']
    >,
    ...(enteredAddress ? { address_seen_by_central: enteredAddress } : {})
  }
})

const settingsValidation = computed(() =>
  props.backendValidation.filter(
    (message) =>
      message.location[0] !== ADDRESS_SEEN_BY_CENTRAL &&
      message.location[0] !== IMPLIED_CHANGES_ACCEPTANCE
  )
)
const addressValidation = computed(() =>
  props.backendValidation.filter((message) => message.location[0] === ADDRESS_SEEN_BY_CENTRAL)
)

const [acceptanceValidation, acceptance] = useValidation(
  computed({
    get: () =>
      data.value[IMPLIED_CHANGES_ACCEPTANCE] as DataBackendImpliedChangesAcceptance | undefined,
    set: (value) => {
      data.value[IMPLIED_CHANGES_ACCEPTANCE] = value
    }
  }),
  [],
  () =>
    props.backendValidation.filter((message) => message.location[0] === IMPLIED_CHANGES_ACCEPTANCE)
)

let askingTimer: ReturnType<typeof setTimeout> | undefined
let latestQuestion = 0

// The elements fill in their defaults while they mount, which is no edit
onMounted(() => watch(() => JSON.stringify(editedValue(data.value)), askAfterEditing))

onBeforeUnmount(() => {
  clearTimeout(askingTimer)
  // Leaving the form makes the answers still to come stale
  ++latestQuestion
})

function askAfterEditing(): void {
  const question = ++latestQuestion
  clearTimeout(askingTimer)
  askingTimer = setTimeout(() => void askForImpliedChanges(question), ASKING_DELAY_MS)
}

async function askForImpliedChanges(question: number): Promise<void> {
  const scope = props.spec.value_scope
  if (scope === null) {
    return
  }
  const answer = await client
    .POST('/domain-types/data_backend/actions/show_implied_changes/invoke', {
      params: { header: { 'Content-Type': 'application/json' } },
      body: { scope, value: editedValue(data.value) }
    })
    .then(unwrap)
    // An invalid value or a failed request leaves the box as it is
    .catch(() => null)
  if (answer !== null && question === latestQuestion) {
    const answered = acceptanceAfterAnswer(acceptance.value, answer)
    // Bypasses the acceptance setter, which clears the refusal: it stays until the box goes
    data.value[IMPLIED_CHANGES_ACCEPTANCE] = answered
    if (answered === undefined) {
      acceptanceValidation.value = []
      // Removing the focused box would drop the focus to the start of the page
      if (impliedChangesBox.value?.contains(document.activeElement)) {
        await nextTick()
        settingsContainer.value?.focus()
      }
    }
  }
}
</script>

<template>
  <div v-if="acceptance" ref="impliedChangesBox">
    <ImpliedChangesAcceptance v-model:acceptance="acceptance" :validation="acceptanceValidation" />
  </div>
  <div ref="settingsContainer" tabindex="-1">
    <FormDictionary v-model:data="data" :spec="settings" :backend-validation="settingsValidation" />
  </div>
  <FormDictionary
    v-if="showAddress"
    v-model:data="data"
    :spec="address"
    :backend-validation="addressValidation"
  />
  <CentralConnectionTest
    v-if="showAddress && props.spec.connection_test_site_id !== null"
    :site-id="props.spec.connection_test_site_id"
    :settings="remoteSettings"
  />
</template>
