<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
A monitored object shown as its name alone, its state in the color of the
text, or of its border or background where the object asks for that.

Chosen where an icon would only add noise — a rack of hosts on a photo of the
rack, say, where the position already says which host it is and only the state
is news.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import { labelTemplate, useMapLabels } from '@/maps/map/composables/useMapLabels'
import type { MapElement, ObjectState } from '@/maps/types/api'
import { objectCaption } from '@/maps/utils/dropdownOptions'
import { onStateColorVar, stateColorVar } from '@/maps/utils/stateColors'

const { _t } = usei18n()
const labels = useMapLabels()

const props = defineProps<{
  object: MapElement
  state: ObjectState | undefined
  iconSize: number
  selected?: boolean
}>()

const caption = computed(() =>
  objectCaption(props.object, props.state, _t, labelTemplate(props.object, labels.value))
)

const configuredStyle = computed(() => {
  const label = props.object.label
  const display = props.object.display
  const stateColor = stateColorVar(props.state?.state)
  const background = display?.state_background ? stateColor : label?.background
  const border = display?.state_border ? stateColor : props.object.label_border
  const x = label?.x ?? 0
  const y = label?.y ?? 0
  return {
    // Without a configured size the pill scales with the icon size the map is
    // set to, so a text object sits at the same visual weight as its neighbours.
    fontSize: `${label?.size ?? Math.max(12, Math.round(props.iconSize * 0.4))}px`,
    // Not the label color: every label carries one, so it would hide the state.
    color:
      display?.text_color ??
      (display?.state_background ? onStateColorVar(props.state?.state) : stateColor),
    background: background && background !== 'transparent' ? background : undefined,
    outline: border ? `${display?.state_border ? 2 : 1}px solid ${border}` : undefined,
    transform: x || y ? `translate(${x}px, ${y}px)` : undefined
  }
})
</script>

<template>
  <div class="maps-map-element-text-pill">
    <div
      class="maps-map-element-text-pill__body"
      :class="selected ? 'maps-map-element-text-pill__body--selected' : ''"
      :style="configuredStyle"
    >
      {{ caption }}
    </div>
  </div>
</template>

<style scoped>
.maps-map-element-text-pill {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.maps-map-element-text-pill__body {
  padding: var(--dimension-2) var(--dimension-4);
  font-weight: var(--font-weight-bold);
  white-space: nowrap;
  background: var(--maps-map-view-label-bg);
  outline: 1px solid var(--border-color-hairline);
  border-radius: var(--border-radius);
  text-shadow: var(--maps-map-view-text-halo);
  pointer-events: none;
}

.maps-map-element-text-pill__body--selected {
  box-shadow:
    0 0 0 2px var(--ux-theme-1),
    0 0 0 4px var(--interactive-accent);
}
</style>
