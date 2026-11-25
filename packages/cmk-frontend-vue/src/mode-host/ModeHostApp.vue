<!--
Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { type AgentSlideout } from 'cmk-shared-typing/typescript/agent_slideout'
import {
  type I18NPingHost,
  type ModeHostAgentConnectionMode,
  type ModeHostFormKeys,
  type ModeHostServerPerSite,
  type ModeHostSite
} from 'cmk-shared-typing/typescript/mode_host'
import { type Ref, onMounted, ref } from 'vue'

import AgentConnectionTest from '@/mode-host/agent-connection-test/AgentConnectionTest.vue'
import PingHost from '@/mode-host/ping-host/PingHost.vue'
import SnmpConnectionTest from '@/mode-host/snmp-connection-test/SnmpConnectionTest.vue'

const props = defineProps<{
  i18n_ping_host: I18NPingHost
  form_keys: ModeHostFormKeys
  sites: Array<ModeHostSite>
  default_relay_id_hash: string
  no_relay_label: string
  server_per_site: Array<ModeHostServerPerSite>
  agent_connection_modes: Array<ModeHostAgentConnectionMode>
  agent_slideout: AgentSlideout
  host_name: string
  is_registered: boolean
  may_diag_host: boolean
}>()

const setupError: Ref<boolean> = ref(!!document.querySelector('.wato .error'))
const formElement: Ref<HTMLFormElement | null> = ref(null)
const hostnameInputElement: Ref<HTMLInputElement | null> = ref(null)
const siteSelectElement: Ref<HTMLSelectElement | null> = ref(null)
const siteInputElement: Ref<HTMLInputElement | null> = ref(null)
const siteDefaultElement: Ref<HTMLDivElement | null> = ref(null)
const ipv4InputElement: Ref<HTMLInputElement | null> = ref(null)
const ipv4InputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const ipv6InputElement: Ref<HTMLInputElement | null> = ref(null)
const ipv6InputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const relayInputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const relaySelectElement: Ref<HTMLSelectElement | null> = ref(null)
const relayDefaultElement: Ref<HTMLDivElement | null> = ref(null)
const ipAddressFamilySelectElement: Ref<HTMLSelectElement | null> = ref(null)
const ipAddressFamilyDefaultElement: Ref<HTMLDivElement | null> = ref(null)
const ipAddressFamilyInputElement: Ref<HTMLInputElement | null> = ref(null)
const tagAgentInputSelectElement: Ref<HTMLSelectElement | null> = ref(null)
const tagAgentInputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const tagAgentDefaultElement: Ref<HTMLDivElement | null> = ref(null)
const cmkConnectionModeSelectElement: Ref<HTMLSelectElement | null> = ref(null)
const cmkConnectionModeDefaultElement: Ref<HTMLDivElement | null> = ref(null)
const cmkConnectionModeInputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const tagSnmpDsSelectElement: Ref<HTMLSelectElement | null> = ref(null)
const tagSnmpDsInputButtonElement: Ref<HTMLInputElement | null> = ref(null)
const tagSnmpDsDefaultElement: Ref<HTMLDivElement | null> = ref(null)

onMounted(() => {
  formElement.value = getElementBySelector(`form[id="form_${props.form_keys.form}"]`)
  hostnameInputElement.value = document.querySelector(
    `input.text[name="${props.form_keys.host_name}"]`
  )
  // Create a fake input element for hostname if it doesn't exist
  // to also be able to add this component for editing hosts
  if (!hostnameInputElement.value) {
    hostnameInputElement.value = document.createElement('input')
    hostnameInputElement.value.style.display = 'none'
    hostnameInputElement.value.name = props.form_keys.host_name
    hostnameInputElement.value.value = props.host_name
  }
  siteInputElement.value = getElementBySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.site}"]`
  )
  ipv4InputElement.value = getElementBySelector(
    `input.text[name="${props.form_keys.ipv4_address}"]`
  )
  ipv6InputElement.value = getElementBySelector(
    `input.text[name="${props.form_keys.ipv6_address}"]`
  )
  siteSelectElement.value = getElementBySelector(`select[name="${props.form_keys.site}"]`)
  siteDefaultElement.value = getElementBySelector(`div[id="attr_default_${props.form_keys.site}"]`)
  ipAddressFamilySelectElement.value = getElementBySelector(
    `select[name="${props.form_keys.ip_address_family}"]`
  )
  ipAddressFamilyDefaultElement.value = getElementBySelector(
    `div[id="attr_default_${props.form_keys.ip_address_family}"]`
  )
  ipAddressFamilyInputElement.value = getElementBySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.ip_address_family}"]`
  )
  ipv4InputButtonElement.value = getElementBySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.ipv4_address}"]`
  )
  ipv6InputButtonElement.value = getElementBySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.ipv6_address}"]`
  )
  tagAgentInputSelectElement.value = getElementBySelector(
    `select[name="${props.form_keys.tag_agent}"]`
  )
  tagAgentInputButtonElement.value = getElementBySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.tag_agent}"]`
  )
  tagAgentDefaultElement.value = getElementBySelector(
    `div[id="attr_default_${props.form_keys.tag_agent}"]`
  )
  cmkConnectionModeSelectElement.value = document.querySelector(
    `select[name="${props.form_keys.cmk_agent_connection}"]`
  )
  cmkConnectionModeDefaultElement.value = document.querySelector(
    `div[id="attr_default_${props.form_keys.cmk_agent_connection}"]`
  )
  cmkConnectionModeInputButtonElement.value = document.querySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.cmk_agent_connection}"]`
  )
  relayInputButtonElement.value = document.querySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.relay}"]`
  )
  relaySelectElement.value = document.querySelector(`select[name="${props.form_keys.relay}"]`)
  relayDefaultElement.value = document.querySelector(
    `div[id="attr_default_${props.form_keys.relay}"]`
  )
  tagSnmpDsSelectElement.value = document.querySelector(
    `select[name="${props.form_keys.tag_snmp_ds}"]`
  )
  tagSnmpDsInputButtonElement.value = document.querySelector(
    `input[id="${props.form_keys.cb_change}_${props.form_keys.tag_snmp_ds}"]`
  )
  tagSnmpDsDefaultElement.value = document.querySelector(
    `div[id="attr_default_${props.form_keys.tag_snmp_ds}"]`
  )
})

function getElementBySelector<T>(selector: string): T {
  const element = document.querySelector(selector) as T | null
  if (!element) {
    throw new Error(`Element with selector "${selector}" not found`)
  }
  return element
}
</script>

<template>
  <PingHost
    v-if="
      may_diag_host &&
      formElement &&
      hostnameInputElement &&
      siteSelectElement &&
      ipv4InputElement &&
      ipv6InputElement &&
      ipAddressFamilySelectElement &&
      ipAddressFamilyDefaultElement &&
      ipAddressFamilyInputElement &&
      ipv4InputButtonElement &&
      ipv6InputButtonElement
    "
    :i18n="i18n_ping_host"
    :form-element="formElement"
    :ip-address-family-select-element="ipAddressFamilySelectElement"
    :ip-address-family-default-element="ipAddressFamilyDefaultElement"
    :ip-address-family-input-element="ipAddressFamilyInputElement"
    :hostname-input-element="hostnameInputElement"
    :ipv4-input-element="ipv4InputElement"
    :ipv4-input-button-element="ipv4InputButtonElement"
    :ipv6-input-element="ipv6InputElement"
    :ipv6-input-button-element="ipv6InputButtonElement"
    :relay-input-button-element="relayInputButtonElement"
    :relay-select-element="relaySelectElement"
    :relay-default-element="relayDefaultElement"
    :site-select-element="siteSelectElement"
    :site-input-element="siteInputElement"
    :site-default-element="siteDefaultElement"
    :sites="sites"
    :default-relay-id-hash="default_relay_id_hash"
    :no-relay-label="no_relay_label"
  ></PingHost>
  <AgentConnectionTest
    v-if="
      formElement &&
      hostnameInputElement &&
      siteSelectElement &&
      siteInputElement &&
      siteDefaultElement &&
      ipv4InputElement &&
      ipv4InputButtonElement &&
      ipv6InputButtonElement &&
      ipv6InputElement &&
      ipAddressFamilySelectElement &&
      ipAddressFamilyDefaultElement &&
      ipAddressFamilyInputElement &&
      tagAgentInputSelectElement &&
      tagAgentInputButtonElement &&
      tagAgentDefaultElement
    "
    :form-element="formElement"
    :change-tag-agent="tagAgentInputButtonElement"
    :tag-agent="tagAgentInputSelectElement"
    :tag-agent-default="tagAgentDefaultElement"
    :hostname-input-element="hostnameInputElement"
    :ipv4-input-element="ipv4InputElement"
    :ipv4-input-button-element="ipv4InputButtonElement"
    :ipv6-input-element="ipv6InputElement"
    :ipv6-input-button-element="ipv6InputButtonElement"
    :site-select-element="siteSelectElement"
    :site-input-element="siteInputElement"
    :site-default-element="siteDefaultElement"
    :ip-address-family-select-element="ipAddressFamilySelectElement"
    :ip-address-family-default-element="ipAddressFamilyDefaultElement"
    :ip-address-family-input-element="ipAddressFamilyInputElement"
    :relay-input-button-element="relayInputButtonElement"
    :relay-select-element="relaySelectElement"
    :relay-default-element="relayDefaultElement"
    :default-relay-id-hash="default_relay_id_hash"
    :no-relay-label="no_relay_label"
    :cmk-agent-connection-mode-select-element="cmkConnectionModeSelectElement"
    :cmk-agent-connection-mode-default-element="cmkConnectionModeDefaultElement"
    :cmk-agent-connection-mode-input-button-element="cmkConnectionModeInputButtonElement"
    :sites="sites"
    :server-per-site="server_per_site"
    :agent-connection-modes="agent_connection_modes"
    :agent-slideout="agent_slideout"
    :setup-error="setupError"
    :is-registered="is_registered"
    :may-diag-host="may_diag_host"
  ></AgentConnectionTest>
  <SnmpConnectionTest
    v-if="
      may_diag_host &&
      formElement &&
      hostnameInputElement &&
      siteSelectElement &&
      siteInputElement &&
      siteDefaultElement &&
      ipv4InputElement &&
      ipv4InputButtonElement &&
      ipv6InputButtonElement &&
      ipv6InputElement &&
      ipAddressFamilySelectElement &&
      ipAddressFamilyInputElement &&
      tagSnmpDsSelectElement &&
      tagSnmpDsInputButtonElement &&
      tagSnmpDsDefaultElement
    "
    :form-element="formElement"
    :change-tag-snmp-ds="tagSnmpDsInputButtonElement"
    :tag-snmp-ds="tagSnmpDsSelectElement"
    :tag-snmp-ds-default="tagSnmpDsDefaultElement"
    :hostname-input-element="hostnameInputElement"
    :ipv4-input-element="ipv4InputElement"
    :ipv4-input-button-element="ipv4InputButtonElement"
    :ipv6-input-element="ipv6InputElement"
    :ipv6-input-button-element="ipv6InputButtonElement"
    :site-select-element="siteSelectElement"
    :site-input-element="siteInputElement"
    :site-default-element="siteDefaultElement"
    :ip-address-family-select-element="ipAddressFamilySelectElement"
    :ip-address-family-input-element="ipAddressFamilyInputElement"
    :sites="sites"
    :form-keys="form_keys"
  ></SnmpConnectionTest>
</template>
