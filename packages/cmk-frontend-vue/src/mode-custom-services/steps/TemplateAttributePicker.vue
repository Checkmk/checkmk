<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkCollapsible, { CmkCollapsibleTitle } from 'cmk-ui-library/components/CmkCollapsible'
import CmkSearchInput from 'cmk-ui-library/components/CmkSearchInput.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed, ref, watch } from 'vue'

import { attributeKindLabel } from '@/telemetry-metrics/attribute-kind'

import {
  type TemplateAttribute,
  type TemplateAttributeGroup,
  groupTemplateAttributes,
  templateMacro
} from '../definition'

const { _t } = usei18n()

const { attributes, truncated } = defineProps<{
  attributes: TemplateAttribute[]
  truncated: boolean
}>()

const emit = defineEmits<{ insert: [macro: string] }>()

const query = ref('')
const closedKinds = ref(new Set<TemplateAttributeGroup['kind']>())

const groups = computed(() => groupTemplateAttributes(attributes, query.value))

watch(query, () => {
  closedKinds.value = new Set()
})

function toggle(kind: TemplateAttributeGroup['kind']): void {
  const closed = new Set(closedKinds.value)
  if (!closed.delete(kind)) {
    closed.add(kind)
  }
  closedKinds.value = closed
}
</script>

<template>
  <div class="mode-custom-services-template-attribute-picker">
    <CmkSearchInput
      v-model="query"
      :placeholder="_t('Search attributes')"
      inline-search-icon
      :show-submit-button="false"
    />
    <CmkParagraph v-if="groups.length === 0">{{
      truncated
        ? _t('No matching attributes among the listed ones.')
        : _t('No matching attributes.')
    }}</CmkParagraph>
    <div
      v-for="group in groups"
      :key="group.kind"
      class="mode-custom-services-template-attribute-picker__group"
    >
      <CmkCollapsibleTitle
        :title="attributeKindLabel(group.kind)"
        :side-title="untranslated(String(group.attributes.length))"
        :open="!closedKinds.has(group.kind)"
        @toggle-open="toggle(group.kind)"
      />
      <CmkCollapsible :open="!closedKinds.has(group.kind)">
        <div class="mode-custom-services-template-attribute-picker__attributes">
          <CmkButton
            v-for="attribute in group.attributes"
            :key="attribute.key"
            variant="optional"
            size="small"
            :title="templateMacro(attribute)"
            @click="emit('insert', templateMacro(attribute))"
            >+ {{ attribute.key }}</CmkButton
          >
        </div>
      </CmkCollapsible>
    </div>
    <CmkParagraph v-if="truncated">{{
      _t('Only the first attributes of each kind are listed.')
    }}</CmkParagraph>
  </div>
</template>

<style scoped>
.mode-custom-services-template-attribute-picker {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
}

.mode-custom-services-template-attribute-picker__group {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-3);
}

.mode-custom-services-template-attribute-picker__attributes {
  display: flex;
  flex-wrap: wrap;
  gap: var(--dimension-3);
  padding-top: var(--dimension-3);
}
</style>
