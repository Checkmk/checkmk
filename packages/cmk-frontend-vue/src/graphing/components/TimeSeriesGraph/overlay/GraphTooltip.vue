<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { getLocalTimeZone } from '@internationalized/date'
import CmkPointerTooltip from 'cmk-ui-library/components/CmkPointerTooltip.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { renderDate, renderDateAndTime, renderTimeOfDay } from 'cmk-ui-library/lib/renderTime'
import { computed } from 'vue'

import type { TimeInterval } from '../../../types'
import { shortWeekday } from '../../../utils/timeFormat'
import MetricAttributeGroups from '../../MetricAttributeGroups.vue'
import type { HoverState } from '../interaction/hover'

const props = defineProps<{
  hoverState: HoverState | null
}>()

const emit = defineEmits<{ dismiss: [] }>()

const { _t } = usei18n()

// Sets a scatterplot's per-service rows apart from the mean and median above them.
const separatorIndex = computed(() => {
  const samples = props.hoverState?.samples ?? []
  if (!props.hoverState?.metricTitle) {
    return -1
  }
  return samples.findIndex(
    (sample, index) => index > 0 && sample.perService && !samples[index - 1]!.perService
  )
})

// Only the hovered line's; every line's would outgrow the tooltip.
const closestSample = computed(() =>
  props.hoverState?.samples.find((sample) => sample.isClosest && sample.attributes.length > 0)
)

function formatInstant(time: number, timeZone: string): string {
  return `${shortWeekday(time, timeZone)}, ${renderDateAndTime(time, timeZone)}`
}

function formatInterval(interval: TimeInterval, timeZone: string): string {
  const endText =
    renderDate(interval.start, timeZone) === renderDate(interval.end, timeZone)
      ? renderTimeOfDay(interval.end, timeZone)
      : formatInstant(interval.end, timeZone)
  return `${formatInstant(interval.start, timeZone)} – ${endText}`
}

const formattedTime = computed(() => {
  if (!props.hoverState) {
    return ''
  }
  const timeZone = getLocalTimeZone()
  const interval = props.hoverState.snapInterval
  return interval === null
    ? formatInstant(props.hoverState.snapTime, timeZone)
    : formatInterval(interval, timeZone)
})
</script>

<template>
  <CmkPointerTooltip :pointer="hoverState" @dismiss="emit('dismiss')">
    <div v-if="hoverState" class="graphing-graph-tooltip">
      <div class="graphing-graph-tooltip__time">{{ formattedTime }}</div>
      <template v-if="hoverState.metricTitle">
        <div class="graphing-graph-tooltip__metric">
          {{ _t('Metric: %{metric}', { metric: hoverState.metricTitle }) }}
        </div>
        <div class="graphing-graph-tooltip__separator" />
      </template>
      <div class="graphing-graph-tooltip__rows">
        <template v-for="(sample, index) in hoverState.samples" :key="sample.metricName">
          <div v-if="index === separatorIndex" class="graphing-graph-tooltip__separator" />
          <div
            class="graphing-graph-tooltip__row"
            :class="{ 'graphing-graph-tooltip__row--is-closest': sample.isClosest }"
          >
            <span class="graphing-graph-tooltip__swatch" :style="{ background: sample.color }" />
            <span class="graphing-graph-tooltip__label">{{ sample.label }}</span>
            <span class="graphing-graph-tooltip__value">{{ sample.formattedValue }}</span>
          </div>
        </template>
      </div>
      <MetricAttributeGroups
        v-if="closestSample"
        class="graphing-graph-tooltip__attributes"
        :attributes="closestSample.attributes"
      />
    </div>
  </CmkPointerTooltip>
</template>

<style scoped>
.graphing-graph-tooltip {
  min-width: 280px;
  max-width: 420px;
}

.graphing-graph-tooltip__metric {
  padding: var(--spacing-half) 8px;
  font-size: var(--font-size-large);
  font-weight: var(--font-weight-bold);
}

.graphing-graph-tooltip__time {
  margin-bottom: var(--spacing);
  padding: var(--spacing-half) 8px;
  font-variant-numeric: tabular-nums;
}

.graphing-graph-tooltip__time:has(+ .graphing-graph-tooltip__metric) {
  margin-bottom: var(--spacing-half);
}

.graphing-graph-tooltip__rows {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.graphing-graph-tooltip__row {
  display: flex;
  align-items: center;
  gap: var(--dimension-3);
  padding: var(--spacing-half) 8px;
  border-radius: var(--border-radius);
}

.graphing-graph-tooltip__row--is-closest {
  background: color-mix(in srgb, var(--font-color) 10%, transparent);
}

.graphing-graph-tooltip__separator {
  margin: var(--spacing-half) 8px;
  border-top: 1px solid var(--border-color-muted);
}

.graphing-graph-tooltip__swatch {
  flex: 0 0 auto;
  width: 4px;
  height: 16px;
  border-radius: var(--border-radius);
}

.graphing-graph-tooltip__label {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.graphing-graph-tooltip__value {
  flex: 0 0 auto;
  padding-left: var(--spacing);
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.graphing-graph-tooltip__attributes {
  margin-top: var(--spacing);
  padding: var(--spacing) 8px 0;
  border-top: 1px solid var(--border-color-muted);
}
</style>
