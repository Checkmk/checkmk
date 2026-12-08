<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import { getLocalTimeZone } from '@internationalized/date'
import CmkIconButton from 'cmk-ui-library/components/CmkIconButton.vue'
import CmkScrollContainer from 'cmk-ui-library/components/CmkScrollContainer.vue'
import ArrowDown from 'cmk-ui-library/components/graphics/ArrowDown.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { renderDate } from 'cmk-ui-library/lib/renderTime'
import useId from 'cmk-ui-library/lib/useId'
import { computed, ref, useTemplateRef } from 'vue'

import type { PinnedSample, SampleIndexRange } from '../../types'
import { hourMinute } from '../../utils/timeFormat'
import MetricAttributesTable from '../MetricAttributesTable.vue'
import type { HorizontalLine, Metric, ShadedRegion, UnitFormat } from '../TimeSeriesGraph'
import {
  CONSOLIDATION_FUNCTIONS,
  type ConsolidationFn,
  DEFAULT_CONSOLIDATION_FN,
  useConsolidationFunctionLabels
} from '../consolidation'
import { attributesOf, hasAttributes } from '../metricAttributes'
import { orderMetricsTopToBottom } from '../metricOrder'
import GraphLegendEyeButton from './GraphLegendEyeButton.vue'
import {
  type MetricStats,
  metricStats as computeMetricStats,
  horizontalLineValue,
  sampleValue,
  withNameToggled
} from './legendUtils'

const { _t, _tn } = usei18n()

const componentId = useId()

const consolidationFunctionLabels = useConsolidationFunctionLabels()

const props = withDefaults(
  defineProps<{
    metrics: Metric[]
    horizontalLines?: HorizontalLine[]
    shadedRegions?: ShadedRegion[]
    consolidationFn?: ConsolidationFn
    hiddenMetricNames?: string[]
    hiddenLineNames?: string[]
    fillHeight?: boolean
    valueResolution?: number | null
    /** The unit the graph labels its value axis in; null leaves each metric in its own unit. */
    axisUnit?: UnitFormat | null
    drawnSamples?: SampleIndexRange | null
    pinnedSample?: PinnedSample | null
    /** Whether the legend reserves a row above the table for the pinned date. */
    pinnedDateRow?: boolean
  }>(),
  {
    horizontalLines: () => [],
    shadedRegions: () => [],
    consolidationFn: DEFAULT_CONSOLIDATION_FN,
    hiddenMetricNames: () => [],
    hiddenLineNames: () => [],
    fillHeight: false,
    valueResolution: null,
    axisUnit: null,
    drawnSamples: null,
    pinnedSample: null,
    pinnedDateRow: false
  }
)

const emit = defineEmits<{
  'update:hiddenMetricNames': [value: string[]]
  'update:hiddenLineNames': [value: string[]]
  hoverMetrics: [names: string[]]
  removePin: []
}>()

const visibleCount = computed(() => props.metrics.length - props.hiddenMetricNames.length)
const visibilityLabel = computed(() =>
  _tn(
    '%{visible} of %{total} metric is visible',
    '%{visible} of %{total} metrics are visible',
    props.metrics.length,
    { visible: visibleCount.value, total: props.metrics.length }
  )
)

// Counts threshold lines too: 5 metrics plus 2 thresholds scrolls where 7 metrics would.
const VISIBLE_ITEM_BUDGET = 7
const ROW_HEIGHT_PX = 24
// The space on either side of the divider under the header and the one above the footer.
const DIVIDER_GAP_PX = 12
const HEADER_ROW_HEIGHT_PX = 40 + DIVIDER_GAP_PX
const rowHeight = `${ROW_HEIGHT_PX}px`
const headerRowHeight = `${HEADER_ROW_HEIGHT_PX}px`
const dividerGap = `${DIVIDER_GAP_PX}px`

const hasFooter = computed(() => props.horizontalLines.length > 0 || props.shadedRegions.length > 0)

const scrollMaxHeight = computed(() => {
  if (props.fillHeight) {
    return 'none'
  }
  const rowsForMetrics = Math.max(1, VISIBLE_ITEM_BUDGET - props.horizontalLines.length)
  const visibleRows = rowsForMetrics + props.horizontalLines.length
  const footerDividerHeight = hasFooter.value ? 2 * DIVIDER_GAP_PX : 0
  return `${HEADER_ROW_HEIGHT_PX + visibleRows * ROW_HEIGHT_PX + footerDividerHeight}px`
})

const displayMetrics = computed(() => orderMetricsTopToBottom(props.metrics))
const anyMetricHidden = computed(() =>
  props.metrics.some((m) => props.hiddenMetricNames.includes(m.metadata.name))
)

function toggleAll() {
  if (anyMetricHidden.value) {
    emit('update:hiddenMetricNames', [])
  } else {
    emit(
      'update:hiddenMetricNames',
      props.metrics.map((m) => m.metadata.name)
    )
  }
}

const metricStats = computed((): Map<string, MetricStats> => {
  const map = new Map<string, MetricStats>()
  for (const m of props.metrics) {
    map.set(
      m.metadata.name,
      computeMetricStats(m, props.valueResolution, props.axisUnit, props.drawnSamples)
    )
  }
  return map
})

const pinLabels = computed(() => {
  if (props.pinnedSample === null) {
    return null
  }
  const timeZone = getLocalTimeZone()
  const date = renderDate(props.pinnedSample.time, timeZone)
  const time = hourMinute(props.pinnedSample.time, timeZone)
  return {
    time,
    title: _t('Pinned: %{date} %{time}', { date, time }),
    date: _t('Pinned date: %{date}', { date })
  }
})

const metricCountButton = useTemplateRef<HTMLButtonElement>('metricCountButton')

function removePin(): void {
  emit('removePin')
  metricCountButton.value?.focus()
}

const expandedMetricNames = ref<string[]>([])

function toggleAttributes(name: string) {
  expandedMetricNames.value = withNameToggled(expandedMetricNames.value, name)
}

function onTitleClick(metric: Metric) {
  if (hasAttributes(metric)) {
    toggleAttributes(metric.metadata.name)
  }
}

function attributesId(index: number): string {
  return `${componentId}-attributes-${index}`
}

/** Guards an expanded row whose metric came back without attributes. */
function showsAttributes(metric: Metric): boolean {
  return hasAttributes(metric) && expandedMetricNames.value.includes(metric.metadata.name)
}

function toggleMetric(name: string) {
  emit('update:hiddenMetricNames', withNameToggled(props.hiddenMetricNames, name))
}

function toggleLine(name: string) {
  emit('update:hiddenLineNames', withNameToggled(props.hiddenLineNames, name))
}
</script>

<template>
  <div
    class="graphing-graph-legend"
    :class="{
      'graphing-graph-legend--fill': fillHeight,
      'graphing-graph-legend--pinned-date-row': pinnedDateRow
    }"
    :style="{
      '--legend-row-height': rowHeight,
      '--legend-header-height': headerRowHeight,
      '--legend-divider-gap': dividerGap
    }"
  >
    <div v-if="pinnedDateRow" class="graphing-graph-legend__pinned-date">{{ pinLabels?.date }}</div>
    <CmkScrollContainer
      class="graphing-graph-legend__scroll"
      :max-height="scrollMaxHeight"
      height="auto"
    >
      <table class="graphing-graph-legend__table">
        <thead>
          <tr class="graphing-graph-legend__header-row">
            <th class="graphing-graph-legend__header--eye">
              <GraphLegendEyeButton
                :hidden="anyMetricHidden"
                :title="anyMetricHidden ? _t('Show all') : _t('Hide all')"
                @toggle="toggleAll"
              />
            </th>
            <th>
              <div class="graphing-graph-legend__header-meta">
                <button
                  ref="metricCountButton"
                  class="graphing-graph-legend__metric-count-btn"
                  :title="anyMetricHidden ? _t('Show all metrics') : _t('Hide all metrics')"
                  @click="toggleAll"
                >
                  {{ visibilityLabel }}
                </button>
              </div>
            </th>
            <th
              v-for="consolidationFunction in CONSOLIDATION_FUNCTIONS"
              :key="consolidationFunction"
              class="graphing-graph-legend__header--stat"
            >
              {{ consolidationFunctionLabels[consolidationFunction] }}
            </th>
            <th class="graphing-graph-legend__header--stat">
              {{ _t('Last') }}
            </th>
            <th
              v-if="pinLabels !== null"
              class="graphing-graph-legend__header--stat"
              :title="pinLabels.title"
              :aria-label="pinLabels.title"
            >
              <span class="graphing-graph-legend__pin-header">
                {{ pinLabels.time }}
                <CmkIconButton
                  class="graphing-graph-legend__remove-pin"
                  name="cancel"
                  primary-color="font"
                  size="xsmall"
                  :title="_t('Remove pin')"
                  @click="removePin"
                />
              </span>
            </th>
          </tr>
        </thead>
        <tbody>
          <template v-for="(m, index) in displayMetrics" :key="m.metadata.name">
            <tr
              class="graphing-graph-legend__row"
              :class="{
                'graphing-graph-legend__row--hidden': hiddenMetricNames.includes(m.metadata.name)
              }"
              @mouseenter="$emit('hoverMetrics', [m.metadata.name])"
              @mouseleave="$emit('hoverMetrics', [])"
            >
              <td class="graphing-graph-legend__cell--eye">
                <GraphLegendEyeButton
                  :hidden="hiddenMetricNames.includes(m.metadata.name)"
                  :aria-label="m.metadata.title"
                  @toggle="toggleMetric(m.metadata.name)"
                />
              </td>
              <td class="graphing-graph-legend__name">
                <div class="graphing-graph-legend__name-content">
                  <span
                    class="graphing-graph-legend__swatch"
                    :style="{ background: m.metadata.color }"
                  />
                  <span
                    class="graphing-graph-legend__title"
                    :class="{ 'graphing-graph-legend__title--toggle': hasAttributes(m) }"
                    :title="m.metadata.title"
                    @click="onTitleClick(m)"
                  >
                    {{ m.metadata.title }}
                  </span>
                  <button
                    v-if="hasAttributes(m)"
                    type="button"
                    class="graphing-graph-legend__attributes-toggle"
                    :class="{
                      'graphing-graph-legend__attributes-toggle--expanded': showsAttributes(m)
                    }"
                    :aria-expanded="showsAttributes(m)"
                    :aria-controls="attributesId(index)"
                    :aria-label="_t('Toggle attributes of %{metric}', { metric: m.metadata.title })"
                    @click="toggleAttributes(m.metadata.name)"
                  >
                    <ArrowDown />
                  </button>
                </div>
              </td>
              <td class="graphing-graph-legend__stat">
                {{ metricStats.get(m.metadata.name)?.min }}
              </td>
              <td class="graphing-graph-legend__stat">
                {{ metricStats.get(m.metadata.name)?.avg }}
              </td>
              <td class="graphing-graph-legend__stat">
                {{ metricStats.get(m.metadata.name)?.max }}
              </td>
              <td class="graphing-graph-legend__stat">
                {{ metricStats.get(m.metadata.name)?.last }}
              </td>
              <td v-if="pinnedSample !== null" class="graphing-graph-legend__stat">
                {{ sampleValue(m, pinnedSample.index, valueResolution, axisUnit) }}
              </td>
            </tr>
            <tr v-if="showsAttributes(m)">
              <td
                :id="attributesId(index)"
                :colspan="pinnedSample === null ? 6 : 7"
                class="graphing-graph-legend__attributes"
              >
                <MetricAttributesTable :attributes="attributesOf(m)" />
              </td>
            </tr>
          </template>
        </tbody>
        <tfoot v-if="hasFooter">
          <tr
            v-for="line in horizontalLines"
            :key="line.name"
            class="graphing-graph-legend__row graphing-graph-legend__line-row"
            :class="{
              'graphing-graph-legend__row--hidden': hiddenLineNames.includes(line.name)
            }"
          >
            <td class="graphing-graph-legend__cell--eye">
              <GraphLegendEyeButton
                :hidden="hiddenLineNames.includes(line.name)"
                :aria-label="line.title"
                @toggle="toggleLine(line.name)"
              />
            </td>
            <td class="graphing-graph-legend__name">
              <div class="graphing-graph-legend__name-content">
                <span class="graphing-graph-legend__swatch" :style="{ background: line.color }" />
                <span class="graphing-graph-legend__title" :title="line.title">
                  {{ line.title }}
                </span>
              </div>
            </td>
            <td></td>
            <td></td>
            <td></td>
            <td class="graphing-graph-legend__stat">
              {{ horizontalLineValue(line, valueResolution, axisUnit) }}
            </td>
            <td v-if="pinnedSample !== null"></td>
          </tr>
          <tr
            v-for="region in shadedRegions"
            :key="region.name"
            class="graphing-graph-legend__row graphing-graph-legend__line-row"
          >
            <td class="graphing-graph-legend__cell--eye"></td>
            <td class="graphing-graph-legend__name">
              <div class="graphing-graph-legend__name-content">
                <span class="graphing-graph-legend__swatch" :style="{ background: region.color }" />
                <span class="graphing-graph-legend__title" :title="region.title">
                  {{ region.title }}
                </span>
              </div>
            </td>
            <td></td>
            <td></td>
            <td></td>
            <td></td>
            <td v-if="pinnedSample !== null"></td>
          </tr>
        </tfoot>
      </table>
    </CmkScrollContainer>
  </div>
</template>

<style scoped lang="scss">
.graphing-graph-legend {
  --swatch-width: 4px;
  --legend-title-min-width: 10em;

  box-sizing: border-box;
  padding: var(--dimension-5);
  background: var(--ux-theme-2);
  border-radius: var(--border-radius);
  font-size: var(--font-size-normal);
  color: var(--font-color);
  width: 100%;
}

.graphing-graph-legend--fill {
  display: flex;
  flex-direction: column;
  flex: 0 1 auto;
  min-height: 0;

  .graphing-graph-legend__scroll {
    flex: 1 1 auto;
    min-height: 0;
  }
}

.graphing-graph-legend__table {
  border-collapse: collapse;
  width: 100%;

  th,
  td {
    padding: 2px;
    vertical-align: middle;
  }
}

.graphing-graph-legend__header-row {
  height: var(--legend-header-height);

  th {
    position: sticky;
    top: 0;
    z-index: 1;
    padding-top: var(--dimension-3);
    padding-bottom: calc(2 * var(--legend-divider-gap));
    text-align: right;
    font-weight: normal;
    white-space: nowrap;
    color: var(--font-color);
    background: var(--ux-theme-2);
    box-shadow:
      inset 0 calc(-1 * var(--legend-divider-gap)) 0 var(--ux-theme-2),
      inset 0 calc(-1 * var(--legend-divider-gap) - 1px) 0 var(--ux-theme-6);
  }
}

.graphing-graph-legend__header-meta {
  display: flex;
  align-items: center;
  gap: 6px;
}

.graphing-graph-legend__metric-count-btn {
  font-weight: inherit;
  background: none;
  border: none;
  padding: 0;
  cursor: pointer;
  color: var(--font-color);
  font-size: inherit;

  &:hover {
    opacity: 0.7;
  }

  &:focus-visible {
    outline: revert;
  }
}

.graphing-graph-legend__row {
  height: var(--legend-row-height);

  &:hover td {
    background: var(--background-row-hover);
  }

  &--hidden .graphing-graph-legend__name,
  &--hidden .graphing-graph-legend__stat {
    color: var(--font-color-secondary);
  }
}

.graphing-graph-legend__line-row td {
  position: sticky;
  bottom: 0;
  background: var(--ux-theme-2);
}

/* Background-coloured shadows keep the row hover off the gaps around the divider. */
.graphing-graph-legend__line-row:first-child td {
  padding-top: calc(2 * var(--legend-divider-gap) + 2px);
  box-shadow:
    inset 0 var(--legend-divider-gap) 0 var(--ux-theme-2),
    inset 0 calc(var(--legend-divider-gap) + 1px) 0 var(--ux-theme-6),
    inset 0 calc(2 * var(--legend-divider-gap)) 0 var(--ux-theme-2);
}

.graphing-graph-legend th.graphing-graph-legend__header--eye,
.graphing-graph-legend td.graphing-graph-legend__cell--eye {
  padding-left: 2px;
  padding-right: 2px;
  text-align: center;
}

.graphing-graph-legend :deep(.graphing-graph-legend-eye-button) {
  margin: 0 auto;
}

.graphing-graph-legend td.graphing-graph-legend__name {
  width: 100%;
  min-width: var(--legend-title-min-width);
  padding-left: var(--dimension-4);
}

.graphing-graph-legend__name-content {
  display: flex;
  align-items: center;
  gap: var(--dimension-3);
  contain: inline-size;
}

.graphing-graph-legend__swatch {
  flex: 0 0 auto;
  width: var(--swatch-width);
  height: 16px;
  border-radius: var(--border-radius);
}

/* The title, not its cell, is what ellipsises, so the toggle stays visible next to it. */
.graphing-graph-legend__title {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.graphing-graph-legend__title--toggle {
  cursor: pointer;
}

.graphing-graph-legend__attributes-toggle {
  flex: 0 0 auto;
  display: flex;
  width: var(--dimension-4);
  height: var(--dimension-3);
  margin: 0;
  padding: 0;
  border: none;
  background: none;
  color: inherit;
  cursor: pointer;
}

.graphing-graph-legend__attributes-toggle--expanded {
  transform: rotate(180deg);
}

.graphing-graph-legend td.graphing-graph-legend__attributes {
  padding: var(--dimension-5) 0 var(--dimension-5) var(--dimension-8);
  background: var(--ux-theme-3);
}

.graphing-graph-legend th.graphing-graph-legend__header--stat,
.graphing-graph-legend td.graphing-graph-legend__stat {
  padding-left: var(--dimension-7);
  text-align: right;
  white-space: nowrap;
}

.graphing-graph-legend td.graphing-graph-legend__stat {
  font-variant-numeric: tabular-nums;
}

.graphing-graph-legend--pinned-date-row {
  padding-top: 0;
}

.graphing-graph-legend__pinned-date {
  box-sizing: content-box;
  height: 1lh;
  padding-top: var(--dimension-3);
  text-align: right;
  font-weight: var(--font-weight-default);
  color: var(--font-color-secondary);
  white-space: nowrap;
}

.graphing-graph-legend__pin-header {
  display: inline-flex;
  align-items: center;
  gap: var(--dimension-3);
  color: var(--interactive-accent-strong);
}

.graphing-graph-legend__remove-pin {
  padding: var(--dimension-3) 0 var(--dimension-3) var(--dimension-3);
  margin: calc(-1 * var(--dimension-3)) 0 calc(-1 * var(--dimension-3))
    calc(-1 * var(--dimension-3));
  opacity: 0.6;

  &:hover {
    opacity: 1;
  }
}

/* Unqualified, so the hidden row's colour still wins. */
.graphing-graph-legend__stat {
  color: var(--font-color-strong);
}
</style>
