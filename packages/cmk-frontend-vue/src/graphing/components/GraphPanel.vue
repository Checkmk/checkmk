<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { getLocalTimeZone } from '@internationalized/date'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { type Ref, computed, onMounted, ref, watch } from 'vue'

import { useBurgerMenu } from '../composables/useBurgerMenu'
import { useGraphInteraction } from '../composables/useGraphInteraction'
import { hasPlottableData } from '../composables/useGraphNotice'
import { useGraphVisibility } from '../composables/useGraphVisibility'
import type {
  GraphPanelEmits,
  GraphPanelProps,
  PinnedSample,
  RequestedTimeRange,
  SampleIndexRange,
  TimeRange,
  TimeRangeCommitKind
} from '../types.ts'
import {
  binnedTimeAxis,
  committedTimeRange,
  continuousTimeAxis,
  pinnedSampleIn,
  sameRequestedTimeRange
} from '../utils/timeRange'
import GraphBrush from './GraphBrush/GraphBrush.vue'
import TimeSeriesGraph, { type ZoomPayload } from './TimeSeriesGraph'
import { deriveYAxis } from './TimeSeriesGraph/yAxis'
import { type ConsolidationFn, DEFAULT_CONSOLIDATION_FN } from './consolidation'
import { CANVAS_MARGIN_LEFT, MIN_ZOOM_TIME_RANGE_SECONDS, PLOT_INSET_X } from './constants'
import GraphHeader from './header/GraphHeader.vue'
import GraphLegend from './legend/GraphLegend.vue'

const { _t } = usei18n()

const props = withDefaults(defineProps<GraphPanelProps>(), {
  figureHeight: 300,
  legendPosition: 'bottom',
  showTimeAxis: true,
  showValueAxis: true
})

const emit = defineEmits<GraphPanelEmits>()

// The step only reaches `timestampAt` in the renderer's decimation, which walks the metrics. A
// fetch assigns the data range and the metrics together, so this stands in only when there are no
// curves at all and nothing reads it.
const NOMINAL_STEP_SECONDS = 60

const timeAxis = computed(() =>
  props.binUnit === undefined
    ? continuousTimeAxis()
    : binnedTimeAxis(props.binUnit, getLocalTimeZone())
)

const baselineTimeRange = computed<TimeRange>(() => {
  if (!props.answer) {
    return { ...props.requestedTimeRange, step: NOMINAL_STEP_SECONDS }
  }
  return timeAxis.value.drawnTimeRange(props.answer.request, props.answer.dataTimeRange)
})

const headerTimeRange = computed<TimeRange | undefined>(() =>
  props.answer ? baselineTimeRange.value : undefined
)

const drawnSamples = computed<SampleIndexRange | null>(() =>
  props.answer
    ? timeAxis.value.drawnSamples(baselineTimeRange.value, props.answer.dataTimeRange)
    : null
)
watch(drawnSamples, (samples) => emit('update:drawnSamples', samples), { immediate: true })

const pinEnabled = computed(() => props.interaction.pin === 'enabled')

const {
  viewValueRange,
  pendingTimeRange,
  inspectionActive,
  zoomMode,
  pinTime,
  onZoom,
  onPan,
  onBrush,
  onReset,
  onRangeChange,
  onPinCreate,
  clearPin
} = useGraphInteraction(
  () => baselineTimeRange.value, // getBaseline
  () => pinEnabled.value, // getShowPin
  () => props.requestedTimeRange, // getRequestedTimeRange
  updateTimeRange, // onTimeRangeCommit
  () => props.answer?.request, // getAnsweredTimeRange
  () => props.failedTimeRange // getFailedTimeRange
)

const pinnedSample = computed<PinnedSample | null>(() =>
  props.answer
    ? pinnedSampleIn(
        pinEnabled.value ? pinTime.value : null,
        baselineTimeRange.value,
        props.answer.dataTimeRange
      )
    : null
)
watch(pinnedSample, (sample) => emit('update:pinnedSample', sample), { immediate: true })

watch(
  () => props.rangeChange,
  (change) => {
    if (change) {
      onRangeChange(change, props.panelKey)
    }
  }
)

function onZoomIntent(payload: ZoomPayload): void {
  emit('inspect')
  onZoom(payload)
}

function onPanIntent(payload: { timeRange: TimeRange }): void {
  emit('inspect')
  onPan(payload)
}

function onBrushIntent(range: RequestedTimeRange, kind: TimeRangeCommitKind): void {
  emit('inspect')
  onBrush(range, kind)
}

const hiddenMetricNames = defineModel<string[]>('hiddenMetricNames', { default: () => [] })
const hiddenLineNames = defineModel<string[]>('hiddenLineNames', { default: () => [] })
const highlightedMetricNames = defineModel<string[]>('highlightedMetricNames', {
  default: () => []
})
const consolidationFn = defineModel<ConsolidationFn>('consolidationFn', {
  default: DEFAULT_CONSOLIDATION_FN
})
const { visibleMetrics, visibleHorizontalLines } = useGraphVisibility(
  () => props.metrics,
  () => props.horizontalLines ?? [],
  { hiddenMetricNames, hiddenLineNames, highlightedMetricNames }
)

// A computed of its own, so that a new snapshot over the same overview keeps the metrics array and
// the brush keeps its buckets.
const brushMetrics = computed(() => props.brushSnapshot?.data.metrics ?? [])
const { visibleMetrics: visibleBrushMetrics } = useGraphVisibility(
  () => brushMetrics.value,
  () => [],
  { hiddenMetricNames }
)

function updateTimeRange(val: RequestedTimeRange, kind: TimeRangeCommitKind) {
  emit('update:requestedTimeRange', committedTimeRange(props.requestedTimeRange, val, kind), kind)
}

const anyMetricShown = computed(() => visibleMetrics.value.length > 0)

const requestedSpan = computed(() => props.requestedTimeRange.end - props.requestedTimeRange.start)

const servedForRequest = computed(() =>
  props.answer && sameRequestedTimeRange(props.answer.request, props.requestedTimeRange)
    ? props.answer.dataTimeRange
    : undefined
)

const zoomFloor = computed(() => timeAxis.value.zoomFloor(servedForRequest.value))

// Time zoom clamps the *requested* window at the floor, so that is the range which reaches it;
// the served window stays a step wider and would never compare equal.
const atMinTimeZoom = computed(() => requestedSpan.value <= zoomFloor.value)

const minTimeRange = computed(() =>
  timeAxis.value.minSpan(MIN_ZOOM_TIME_RANGE_SECONDS, servedForRequest.value)
)

const graphRenderer = ref<InstanceType<typeof TimeSeriesGraph> | null>(null)

// A landing fetch can be what reveals the floor, with no gesture to refuse; stated once on entering.
let floorAnnounced = false
function announceFloorOnLanding(): void {
  if (servedForRequest.value === undefined || props.interaction.zoom !== 'enabled') {
    return
  }
  if (!atMinTimeZoom.value) {
    floorAnnounced = false
    return
  }
  if (!floorAnnounced) {
    floorAnnounced = true
    graphRenderer.value?.showMaxZoomHint()
  }
}
watch(servedForRequest, announceFloorOnLanding, { flush: 'post' })
onMounted(announceFloorOnLanding)

const effectiveYAxis = computed(() => deriveYAxis(props.metrics, props.yAxis ?? null))

// The add-to target is what the burger menu exists for; the shared composable loads the menu for
// its type and hands each action the graph as the backends address it.
const { showBurgerMenu, burgerMenuGroups, triggerBurgerMenuAction } = useBurgerMenu(
  () => props.addTo,
  () => props.interaction.burger === 'enabled',
  () => props.requestedTimeRange,
  () => consolidationFn.value,
  () => viewValueRange.value
)

const zoomControlsEnabled: Ref<boolean> = computed(
  () => props.interaction.zoom === 'enabled' || props.interaction.panning === 'enabled'
)

const showGraphHeader: Ref<boolean> = computed(
  () =>
    props.showTitle ||
    props.showTimestamp ||
    props.interaction.burger === 'enabled' ||
    zoomControlsEnabled.value ||
    props.showConsolidation
)

// The renderer sizes its own value-axis margin to the labels it draws; the brush track mirrors
// it so the strip stays under the plot.
const plotLeft = ref(CANVAS_MARGIN_LEFT)
const valueResolution = ref<number | null>(null)
watch(valueResolution, (resolution) => emit('update:valueResolution', resolution))
const brushPlotWidth = computed(() => props.figureWidth - plotLeft.value - PLOT_INSET_X)

const legendAlignedWithPlot = computed(() =>
  props.legendPosition === 'bottom'
    ? { marginLeft: `${plotLeft.value}px`, width: `calc(100% - ${plotLeft.value}px)` }
    : undefined
)
</script>

<template>
  <div
    class="graphing-graph-panel"
    :class="{ 'graphing-graph-panel--hover-graph': isHoverGraph }"
    :style="{ width: `${figureWidth}px` }"
  >
    <div
      class="graphing-graph-panel__container"
      :class="{ 'graphing-graph-panel__container--legend-right': legendPosition === 'right' }"
    >
      <div class="graphing-graph-panel__canvas-area">
        <GraphHeader
          v-if="showGraphHeader"
          v-model:zoom-mode="zoomMode"
          v-model:consolidation-fn="consolidationFn"
          class="graphing-graph-panel__header"
          :title="title"
          :show-title="showTitle"
          :time-range="headerTimeRange"
          :show-timestamp="showTimestamp"
          :show-controls="zoomControlsEnabled"
          :show-consolidation="showConsolidation"
          :show-burger-menu="showBurgerMenu"
          :burger-menu-groups="burgerMenuGroups"
          :is-hover-graph="isHoverGraph"
          @do-action="triggerBurgerMenuAction"
        />

        <div
          class="graphing-graph-panel__plot"
          :class="{ 'graphing-graph-panel__plot--inert': !anyMetricShown }"
        >
          <TimeSeriesGraph
            ref="graphRenderer"
            :view_time_range="baselineTimeRange"
            :data_time_range="answer?.dataTimeRange"
            :metrics="visibleMetrics"
            :horizontal_lines="visibleHorizontalLines"
            :shaded_regions="shadedRegions ?? []"
            :fit-horizontal-lines="fitHorizontalLines"
            :value-range="viewValueRange"
            :zoom-mode="zoomMode"
            :size="{ width: figureWidth, height: figureHeight, mode: 'fixed' }"
            :bin-unit="timeAxis.binUnit"
            :min-time-range="minTimeRange"
            :at-min-time-zoom="atMinTimeZoom"
            :min-value-range="null"
            :show-time-axis="showTimeAxis"
            :show-value-axis="showValueAxis"
            :min-value-axis-width="minValueAxisWidth"
            :consolidation-function="consolidationFn"
            :inspecting="inspectionActive"
            :pan-enabled="interaction.panning === 'enabled'"
            :zoom-enabled="interaction.zoom === 'enabled'"
            :pin-enabled="pinEnabled"
            :options="{
              header: { title: title ?? null, show_graph_time: false },
              name: title ?? '',
              x_axis: null,
              y_axis: effectiveYAxis,
              font_size_pt: 10
            }"
            :highlighted-metric-names="highlightedMetricNames"
            :pin-time="pinTime"
            :pending-time-range="pendingTimeRange"
            @zoom="onZoomIntent"
            @pan="onPanIntent"
            @reset="onReset"
            @pin-create="onPinCreate"
            @pin-action="clearPin"
            @update:plot-left="plotLeft = $event"
            @update:value-resolution="valueResolution = $event"
          />
          <CmkAlert
            v-if="answer && hasPlottableData(metrics) && !anyMetricShown"
            class="graphing-graph-panel__empty-state"
            variant="info"
            :text="_t('All metrics are hidden')"
          />
          <slot name="notice" />
        </div>

        <GraphBrush
          v-if="interaction.brush === 'enabled' && brushSnapshot && answer"
          class="graphing-graph-panel__brush"
          :metrics="visibleBrushMetrics"
          :domain="brushSnapshot.drawnDomain"
          :data-domain="brushSnapshot.data.dataTimeRange"
          :window="brushSnapshot.window"
          :min-span="minTimeRange"
          :bin-unit="timeAxis.binUnit"
          :width="figureWidth"
          :plot-left="plotLeft"
          :plot-width="brushPlotWidth"
          :pin-time="pinnedSample?.time ?? null"
          @update:requested-time-range="onBrushIntent"
        />
      </div>

      <GraphLegend
        v-if="showLegend"
        class="graphing-graph-panel__legend"
        :class="{ 'graphing-graph-panel__legend--below-brush': interaction.brush === 'enabled' }"
        :style="legendAlignedWithPlot"
        :metrics="metrics"
        :horizontal-lines="horizontalLines ?? []"
        :shaded-regions="shadedRegions ?? []"
        :consolidation-fn="consolidationFn"
        :hidden-metric-names="hiddenMetricNames"
        :hidden-line-names="hiddenLineNames"
        :value-resolution="valueResolution"
        :axis-unit="effectiveYAxis?.unit ?? null"
        :drawn-samples="drawnSamples"
        :pinned-sample="pinnedSample"
        :pinned-date-row="pinEnabled && interaction.brush !== 'enabled'"
        @update:hidden-metric-names="hiddenMetricNames = $event"
        @update:hidden-line-names="hiddenLineNames = $event"
        @hover-metrics="highlightedMetricNames = $event"
        @remove-pin="clearPin"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
.graphing-graph-panel--hover-graph {
  background-color: var(--ux-theme-5);
  border: 1px solid var(--border-color-emphasis);
}

.graphing-graph-panel__header {
  margin-bottom: var(--dimension-3);
}

.graphing-graph-panel__container--legend-right {
  display: flex;
  align-items: flex-start;
  gap: calc(var(--spacing) * 3);
}

.graphing-graph-panel__canvas-area {
  flex: 1;
  min-width: 0;
}

.graphing-graph-panel__brush {
  display: block;
  margin-top: var(--dimension-4);
}

.graphing-graph-panel__plot {
  position: relative;
}

.graphing-graph-panel__plot--inert {
  pointer-events: none;
}

.graphing-graph-panel__empty-state {
  pointer-events: none;
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  max-width: 100%;
  margin: 0;
}

.graphing-graph-panel__legend {
  margin-top: var(--spacing-double);

  &--below-brush {
    margin-top: var(--spacing);
  }

  .graphing-graph-panel__container--legend-right & {
    width: 480px;
    flex-shrink: 0;
    margin-top: 0;
  }
}
</style>
