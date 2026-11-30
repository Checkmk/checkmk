<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
How the object is drawn: as an icon, as plain text, or as a gadget reading one
of its metrics. Plain text shows the state through its color, its border or
its background.
-->
<script setup lang="ts">
import CmkDropdown from 'cmk-ui-library/components/CmkDropdown/CmkDropdown.vue'
import CmkCheckbox from 'cmk-ui-library/components/user-input/CmkCheckbox.vue'
import CmkInput from 'cmk-ui-library/components/user-input/CmkInput.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import ImagePicker from '@/maps/image-library/components/ImagePicker.vue'
import type { ObjectMetrics } from '@/maps/map/edit/composables/useObjectMetrics'
import PropertyRow from '@/maps/map/edit/properties/PropertyRow.vue'
import PropertySection from '@/maps/map/edit/properties/PropertySection.vue'
import type { ObjectForm } from '@/maps/map/edit/properties/objectForm'
import MapsColorInput from '@/maps/shared/components/MapsColorInput.vue'
import MapsSuggestionField from '@/maps/shared/components/MapsSuggestionField.vue'
import { GADGET_DEFAULT_SIZE } from '@/maps/utils/gadget'

const props = defineProps<{
  metrics: ObjectMetrics
  /** The map's own icon size, shown as the placeholder an object inherits. */
  mapIconSize?: number | null | undefined
  /** Whether the object has a state of its own, which a custom icon has to carry. */
  stateful: boolean
}>()

const form = defineModel<ObjectForm>('form', { required: true })

const { _t } = usei18n()

const viewTypeOptions = computed(() => ({
  type: 'fixed' as const,
  suggestions: [
    { name: 'icon', title: _t('Icon') },
    { name: 'text', title: _t('Text only') },
    { name: 'gadget', title: _t('Gadget') }
  ]
}))

const gadgetTypeOptions = computed(() => ({
  type: 'fixed' as const,
  suggestions: [
    { name: 'gauge', title: _t('Gauge') },
    { name: 'bar', title: _t('Bar') },
    { name: 'trafficlight', title: _t('Traffic light') },
    { name: 'value', title: _t('Value') }
  ]
}))

const isGadget = computed(() => form.value.display.mode === 'gadget')
const isText = computed(() => form.value.display.mode === 'text')

const inheritedSize = computed(() => (isGadget.value ? GADGET_DEFAULT_SIZE : props.mapIconSize))
const sizePlaceholder = computed(() =>
  inheritedSize.value !== null && inheritedSize.value !== undefined
    ? untranslated(String(inheritedSize.value))
    : untranslated('')
)
// An empty size inherits. Said in words, because a bare grey number beside
// other fields' white values reads as a disabled field.
const sizeInherited = computed(
  () => form.value.display.image_size === undefined || String(form.value.display.image_size) === ''
)
</script>

<template>
  <PropertySection :title="_t('Appearance')">
    <PropertyRow :label="_t('View type')">
      <CmkDropdown
        floating
        :model-value="form.display.mode"
        :options="viewTypeOptions"
        :label="_t('View type')"
        width="fill"
        @update:model-value="form.display.mode = ($event ?? 'icon') as typeof form.display.mode"
      />
    </PropertyRow>
    <template v-if="isText">
      <PropertyRow v-slot="{ id, label }" labels-control :label="_t('Text color')">
        <MapsColorInput
          v-model="form.display.text_color"
          :label="label"
          :input-id="id"
          :enable-label="_t('Fixed color')"
          default-color="#ffffff"
        />
      </PropertyRow>
      <PropertyRow :label="_t('Show state as')">
        <div class="maps-appearance-section__checks">
          <CmkCheckbox v-model="form.display.state_border" :label="_t('Border')" />
          <CmkCheckbox v-model="form.display.state_background" :label="_t('Background')" />
        </div>
      </PropertyRow>
      <p class="maps-appearance-section__note">
        {{ _t('Without a fixed color, the text shows the state.') }}
      </p>
    </template>

    <template v-else>
      <PropertyRow v-slot="{ id }" labels-control :label="_t('Size')">
        <CmkInput
          :id="id"
          v-model="form.display.image_size"
          type="number"
          min="1"
          max="4096"
          unit="px"
          :placeholder="sizePlaceholder"
        />
        <span v-if="sizeInherited" class="maps-appearance-section__note">
          {{ isGadget ? _t('Gadget default') : _t('Map default') }}
        </span>
      </PropertyRow>

      <template v-if="isGadget">
        <PropertyRow :label="_t('Gadget type')">
          <CmkDropdown
            floating
            :model-value="form.display.gadget_type"
            :options="gadgetTypeOptions"
            :label="_t('Gadget type')"
            width="fill"
            @update:model-value="form.display.gadget_type = $event ?? ''"
          />
        </PropertyRow>
        <PropertyRow :label="_t('Metric')">
          <MapsSuggestionField
            v-model="form.display.gadget_metric"
            :label="_t('Metric')"
            :list="metrics.metrics"
            :placeholder="_t('first metric')"
            :empty-hint="_t('No metrics available')"
          />
        </PropertyRow>
      </template>

      <PropertyRow v-else :label="_t('Custom icon')" tall>
        <div class="maps-appearance-section__icon">
          <ImagePicker v-model="form.display.image" />
          <p v-if="stateful" class="maps-appearance-section__note">
            {{ _t('Replaces the state icon. The state is then shown as a ring around it.') }}
          </p>
        </div>
      </PropertyRow>
    </template>
  </PropertySection>
</template>

<style scoped>
.maps-appearance-section__icon {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--dimension-3);
  min-width: 0;
}

.maps-appearance-section__checks {
  display: flex;
  flex-wrap: wrap;
  gap: var(--dimension-5);
}

.maps-appearance-section__note {
  margin: 0;
  color: var(--font-color-dimmed);
}
</style>
