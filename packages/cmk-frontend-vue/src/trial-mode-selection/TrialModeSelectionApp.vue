<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { type TrialModeSelectionProps } from 'cmk-shared-typing/typescript/trial_mode_selection_props'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { onMounted } from 'vue'

import TrialModeSelectionCodeEntry from './screens/TrialModeSelectionCodeEntry.vue'
import TrialModeSelectionEmailEntry from './screens/TrialModeSelectionEmailEntry.vue'
import TrialModeSelectionEndpointUnreachable from './screens/TrialModeSelectionEndpointUnreachable.vue'
import TrialModeSelectionEntryChoice from './screens/TrialModeSelectionEntryChoice.vue'
import TrialModeSelectionLicensePending from './screens/TrialModeSelectionLicensePending.vue'
import TrialModeSelectionLicenseVerification from './screens/TrialModeSelectionLicenseVerification.vue'
import TrialModeSelectionTrialVerified from './screens/TrialModeSelectionTrialVerified.vue'
import TrialModeSelectionUnverifiedTrial from './screens/TrialModeSelectionUnverifiedTrial.vue'
import { sendTrialPing } from './trialPing'
import { useTrialModeSelection } from './useTrialModeSelection'

const { _t } = usei18n()

const props = defineProps<TrialModeSelectionProps>()

const {
  screen,
  email,
  saving,
  saveFailed,
  resendCooldown,
  emailSalt,
  sendRequestInFlight,
  errorMessage,
  startTrial,
  retryTrial,
  continueUnverified,
  sendCode,
  resendCode,
  goTo,
  startMonitoring,
  verifyNow,
  verifyLater
} = useTrialModeSelection(props)

onMounted(() => sendTrialPing(props.ping_url, props.ping_id, props.checkmk_omd_version))
</script>

<template>
  <div class="trial-mode-selection-app">
    <CmkAlert
      v-if="saveFailed"
      variant="error"
      :text="_t('Saving your selection failed. Please try again.')"
    />

    <TrialModeSelectionEntryChoice
      v-if="screen === 'choice'"
      :trial-length-days="props.trial_length_days"
      @trial="startTrial"
      @customer="goTo('verification')"
    />

    <TrialModeSelectionLicenseVerification
      v-else-if="screen === 'verification'"
      :saving="saving"
      @back="goTo('choice')"
      @verify-now="verifyNow"
      @verify-later="verifyLater"
    />

    <TrialModeSelectionLicensePending
      v-else-if="screen === 'pending'"
      :trial-end-timestamp="props.trial_end_timestamp"
      :trial-length-days="props.trial_length_days"
      :free-services-limit="props.free_services_limit"
      :reprompt-hours="props.license_verification_reprompt_hours"
      @start-monitoring="startMonitoring"
    />

    <TrialModeSelectionEndpointUnreachable
      v-else-if="screen === 'unreachable'"
      :domain="props.verification_domain"
      :saving="saving"
      @back="goTo('choice')"
      @retry="retryTrial"
      @continue-offline="continueUnverified('offline')"
    />

    <TrialModeSelectionUnverifiedTrial
      v-else-if="screen === 'unverified'"
      :trial-end-timestamp="props.trial_end_timestamp"
      :trial-length-days="props.trial_length_days"
      :free-services-limit="props.free_services_limit"
      :reprompt-hours="props.unverified_trial_reprompt_hours"
      @start-monitoring="startMonitoring"
    />

    <TrialModeSelectionEmailEntry
      v-else-if="screen === 'email'"
      v-model:email="email"
      :trial-length-days="props.trial_length_days"
      @back="goTo('choice')"
      @send-code="sendCode"
    />

    <TrialModeSelectionCodeEntry
      v-else-if="screen === 'code'"
      :email="email"
      :email-salt="emailSalt"
      :resend-cooldown="resendCooldown"
      :send-code-error-message="errorMessage"
      :send-request-in-flight="sendRequestInFlight"
      :saving="saving"
      :verify-url="props.verification_url"
      @back="goTo('email')"
      @resend="resendCode"
      @verified="goTo('success')"
      @continue-unverified="continueUnverified('code_entry_error')"
    />

    <TrialModeSelectionTrialVerified
      v-else-if="screen === 'success'"
      :email="email"
      :edition-title="props.edition_title"
      :trial-end-timestamp="props.trial_end_timestamp"
      :trial-length-days="props.trial_length_days"
      :saving="saving"
      @start-monitoring="startMonitoring"
    />

    <CmkParagraph class="trial-mode-selection-app__footer">
      {{ _t('Signed in as %{user}.', { user: props.user_name }) }}
      <a :href="props.logout_url">{{ _t('Log out') }}</a>
    </CmkParagraph>
  </div>
</template>

<style scoped>
.trial-mode-selection-app__footer {
  color: var(--font-color-dimmed);
  margin-top: var(--dimension-8);

  a {
    color: var(--font-color-dimmed);
    text-decoration: underline;
  }
}
</style>
