<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type {
  GlobalSettingsTopic,
  GlobalSettingsVariable
} from 'cmk-shared-typing/typescript/global_settings'
import CmkAccordionItem from 'cmk-ui-library/components/CmkAccordion/CmkAccordionItem.vue'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkChip from 'cmk-ui-library/components/CmkChip.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import type { GlobalSettingsScope } from '../api'
import { type ModificationFilter, isModified, isSiteOverride } from '../lib/values'
import GlobalSettingsVariableRow from './GlobalSettingsVariableRow.vue'

const { _t } = usei18n()

const props = defineProps<{
  topic: GlobalSettingsTopic
  scope: GlobalSettingsScope
  value: string
  /** The variables to show, or null while no search narrows them. */
  match: ReadonlySet<string> | null
  query: string
}>()

const emit = defineEmits<{
  edit: [variable: GlobalSettingsVariable]
  filter: [filter: ModificationFilter]
}>()

// Only the variable array is filtered, so the header counts below stay totals.
const shownVariables = computed(() => {
  const match = props.match
  return match === null
    ? props.topic.variables
    : props.topic.variables.filter((variable) => match.has(variable.name))
})

const assistantNeedsMcpServer = computed(() => {
  const variables = props.topic.variables
  const mcpServer = variables.find((variable) => variable.name === 'site_mcp_server')
  return (
    mcpServer !== undefined &&
    mcpServer.current.value !== true &&
    variables.some((variable) => variable.name === 'site_ai_control_plane')
  )
})

const modifiedCount = computed(() => props.topic.variables.filter(isModified).length)
const siteOverrideCount = computed(() => props.topic.variables.filter(isSiteOverride).length)
const modifiedCountLabel = computed(() =>
  props.scope.type === 'site'
    ? _t('%{count} modified globally', { count: modifiedCount.value })
    : _t('%{count} modified', { count: modifiedCount.value })
)
const modifiedFilterLabel = computed(() =>
  props.scope.type === 'site'
    ? _t('Show only the settings modified globally')
    : _t('Show only the modified settings')
)
const siteOverrideCountLabel = computed(() =>
  props.scope.type === 'site'
    ? _t('%{count} overridden on this site', { count: siteOverrideCount.value })
    : _t('%{count} overridden on sites', { count: siteOverrideCount.value })
)
const siteOverrideFilterLabel = computed(() =>
  props.scope.type === 'site'
    ? _t('Show only the settings this site overrides')
    : _t('Show only the settings the sites override')
)
</script>

<template>
  <CmkAccordionItem :value="value" :icon="topic.icon" class="global-settings-topic">
    <template #header>
      <div class="global-settings-topic__header">
        <span class="global-settings-topic__headline">{{ topic.headline }}</span>
        <span class="global-settings-topic__subline">{{ topic.subline }}</span>
      </div>
    </template>
    <template #header-right>
      <CmkChip
        v-if="modifiedCount > 0"
        color="others"
        variant="outline"
        :title="modifiedFilterLabel"
        @click="emit('filter', 'modified')"
      >
        {{ modifiedCountLabel }}
      </CmkChip>
      <CmkChip
        v-if="siteOverrideCount > 0"
        color="others"
        variant="outline"
        :title="siteOverrideFilterLabel"
        @click="emit('filter', 'site')"
      >
        {{ siteOverrideCountLabel }}
      </CmkChip>
    </template>
    <template #content>
      <CmkAlert
        v-if="topic.warning !== null"
        variant="warning"
        :text="untranslated(topic.warning)"
      />
      <CmkAlert
        v-if="assistantNeedsMcpServer"
        variant="info"
        :text="
          _t(
            'Enable the MCP server to use the AI assistant. The assistant reads site data through the MCP server.'
          )
        "
      />
      <div class="global-settings-topic__rows">
        <GlobalSettingsVariableRow
          v-for="variable in shownVariables"
          :key="variable.name"
          :variable="variable"
          :query="query"
          @edit="emit('edit', variable)"
        />
      </div>
    </template>
  </CmkAccordionItem>
</template>

<style scoped>
/* stylelint-disable-next-line selector-pseudo-class-no-unknown, checkmk/vue-bem-naming-convention */
.global-settings-topic :deep(.cmk-accordion-item__content-wrapper) {
  padding: 20px 30px;
}

/* The rows reach into the left padding by their small edit icon (12px) and
   its gap, so the setting names stay aligned with the rest of the content. */
.global-settings-topic__rows {
  margin-left: calc(-12px - var(--dimension-4));
  overflow-x: auto;
}

.global-settings-topic__header {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--dimension-2);
}

.global-settings-topic__headline {
  color: var(--font-color);
  font-size: var(--font-size-large);
  font-weight: var(--font-weight-bold);
}

.global-settings-topic__subline {
  color: var(--global-settings-topic-subline-color);
  font-size: var(--font-size-normal);
  font-weight: var(--font-weight-default);
}
</style>
