<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script lang="ts">
import { type PanelConfigFor, listOptions } from '@ucl/_ucl/components/detail-page'
import { type inputHeights, type inputSizes } from 'cmk-ui-library/components/user-input/sizes'
import { type inputVariants } from 'cmk-ui-library/components/user-input/variants'

import codeExample from './UclCmkInputCodeExample.vue?raw'

export const a11yData = [
  {
    keys: ['Tab'],
    description: 'Moves keyboard focus to the input field.'
  },
  {
    keys: [['Shift', 'Tab']],
    description: 'Moves focus to the input field from the next focusable element in reverse order.'
  },
  {
    keys: ['ArrowLeft', 'ArrowRight'],
    description: 'Moves the cursor one character to the left or right within the input content.'
  },
  {
    keys: ['End'],
    description: 'Moves the cursor to the end of the input content.'
  }
]

type InputType = 'text' | 'number' | 'date' | 'time' | 'password'
type HeightOption = keyof typeof inputHeights | 'standard'
type VariantOption = keyof typeof inputVariants | 'standard'

export const panelConfig = {
  modelValue: {
    type: 'string' as const,
    title: 'Value',
    initialState: 'Checkmk Admin'
  },
  type: {
    type: 'list' as const,
    title: 'Type',
    options: listOptions<InputType>({
      text: 'Text',
      number: 'Number',
      password: 'Password',
      date: 'Date',
      time: 'Time'
    }),
    initialState: 'text' as InputType
  },
  fieldSize: {
    type: 'list' as const,
    title: 'Size',
    help: 'This Only affects text inputs and controls the width of the input field.',
    options: listOptions<keyof typeof inputSizes>({
      small: 'Small',
      medium: 'Medium',
      large: 'Large',
      fill: 'Fill'
    }),
    initialState: 'small' as const
  },
  fieldHeight: {
    type: 'list' as const,
    title: 'Height',
    help: 'Small and medium give the field the height of a small or medium CmkButton, for a field next to such a button. Standard keeps the regular form field.',
    options: listOptions<HeightOption>({
      standard: 'Standard',
      small: 'Small',
      medium: 'Medium'
    }),
    initialState: 'standard' as HeightOption
  },
  variant: {
    type: 'list' as const,
    title: 'Variant',
    help: 'Outlined draws a border around the field, at any height. Standard keeps the filled field without a border.',
    options: listOptions<VariantOption>({
      standard: 'Standard',
      outlined: 'Outlined'
    }),
    initialState: 'standard' as VariantOption
  },
  unit: {
    type: 'string' as const,
    title: 'Unit',
    initialState: ''
  },
  inline: {
    type: 'boolean' as const,
    title: 'Inline',
    help: 'When enabled, the input renders inline-block and flows on the same line as surrounding text; when disabled it occupies its own block-level line.',
    initialState: false
  },
  externalErrors: {
    type: 'string' as const,
    title: 'External Error',
    initialState: ''
  },
  hideValidationMessage: {
    type: 'boolean' as const,
    title: 'Hide validation message',
    help: 'When enabled, the field keeps its invalid styling but does not render the validation message, letting a parent place it elsewhere.',
    initialState: false
  }
} satisfies PanelConfigFor<typeof CmkInput>
</script>

<script setup lang="ts">
import {
  PanelStateCreator,
  UclDetailPageAccessibility,
  UclDetailPageCodeExample,
  UclDetailPageComponent,
  UclDetailPageHeader,
  UclDetailPageLayout,
  UclPropertiesPanel
} from '@ucl/_ucl/components/detail-page'
import CmkInput from 'cmk-ui-library/components/user-input/CmkInput.vue'

defineProps<{ screenshotMode: boolean }>()

const propState = new PanelStateCreator<typeof CmkInput>().createRef(panelConfig)
</script>

<template>
  <UclDetailPageLayout>
    <UclDetailPageHeader>CmkInput</UclDetailPageHeader>

    <UclDetailPageComponent>
      <div>
        <CmkInput
          v-model="propState.modelValue"
          :type="propState.type"
          :field-size="propState.fieldSize"
          :field-height="propState.fieldHeight === 'standard' ? undefined : propState.fieldHeight"
          :variant="propState.variant === 'standard' ? undefined : propState.variant"
          :unit="propState.unit"
          :inline="propState.inline"
          :external-errors="propState.externalErrors ? [propState.externalErrors] : []"
          :hide-validation-message="propState.hideValidationMessage"
        />
        Adjacent text to CmkInput
      </div>
      <template #properties>
        <UclPropertiesPanel v-model="propState" :config="panelConfig" />
      </template>
    </UclDetailPageComponent>

    <UclDetailPageCodeExample :code="codeExample" />

    <UclDetailPageAccessibility :data="a11yData" />
  </UclDetailPageLayout>
</template>
