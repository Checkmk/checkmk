<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import { getLocalTimeZone } from '@internationalized/date'
import CmkIcon from 'cmk-ui-library/components/CmkIcon'
import CmkSurfaceNotice from 'cmk-ui-library/components/CmkSurfaceNotice.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { LOADING_AFFORDANCE_DELAY_MS, useDelayedFlag } from 'cmk-ui-library/lib/useDelayedFlag'
import { useResizeObserver } from 'cmk-ui-library/lib/useResizeObserver'
import useTimer from 'cmk-ui-library/lib/useTimer.ts'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useBurgerMenu } from '../../composables/useBurgerMenu'
import { fetchGraphDataByDefinition, useGraphData } from '../../composables/useGraphData'
import { useGraphInteraction } from '../../composables/useGraphInteraction'
import { hasPlottableData, useGraphNotice, useNoDataNotice } from '../../composables/useGraphNotice'
import { useGraphVisibility } from '../../composables/useGraphVisibility'
import type {
  PinnedSample,
  RequestedTimeRange,
  SampleIndexRange,
  TimeRangeCommitKind
} from '../../types.ts'
import {
  binnedTimeAxis,
  committedTimeRange,
  continuousTimeAxis,
  pinnedSampleIn,
  sameRequestedTimeRange
} from '../../utils/timeRange'
import GraphBurgerMenu from '../GraphBurgerMenu.vue'
import GraphTimestamp from '../GraphTimestamp.vue'
import TimeSeriesGraph, {
  type GraphOptions,
  type Metric,
  type Size,
  type TimeRange
} from '../TimeSeriesGraph'
import { deriveYAxis } from '../TimeSeriesGraph/yAxis'
import { DEFAULT_CONSOLIDATION_FN } from '../consolidation'
import { CANVAS_MARGIN_HORIZONTAL } from '../constants'
import GraphLegend from '../legend/GraphLegend.vue'
import GraphLegendCompact from '../legend/GraphLegendCompact.vue'
import { computeEpochTimeRange } from './computeEpochTimeRange'
import type { GraphFigureProps } from './types.ts'

const { _t } = usei18n()

const MIN_FIGURE_SIZE = 50
const REFRESH_INTERVAL_MS = 60_000
const FONT_SIZE_PT = 8

const props = withDefaults(defineProps<GraphFigureProps>(), {
  combinationMode: null,
  legend: 'none',
  showTimestamp: false,
  showBurgerMenu: false,
  showPin: false,
  showTimeAxis: true,
  showValueAxis: true,
  showMargin: false
})

const emit = defineEmits<{
  commitTimeRange: [range: RequestedTimeRange]
}>()

const slots = defineSlots<{
  /** Controls of the embedding component at the end of the header. They call `setShown` with
   * whether they show anything, so the header takes no room while they show nothing, and
   * `highlight` with the names of the metrics to highlight, as hovering the legend does. */
  'header-actions'?(props: {
    metrics: Metric[]
    timeRange: RequestedTimeRange
    setShown: (shown: boolean) => void
    highlight: (metricNames: string[]) => void
  }): unknown
}>()

const graphAreaDiv = ref<HTMLDivElement | null>(null)
const graphAreaSize = ref<{ width: number; height: number } | null>(null)
const { observe } = useResizeObserver((entries) => {
  const size = entries[0]!.contentBoxSize![0]!
  graphAreaSize.value = { width: size.inlineSize, height: size.blockSize }
})
observe(graphAreaDiv)

// The renderer draws into this outer figure size and insets the axis/label margins itself, so the
// figure fills the whole measured graph area; subtracting the margins here would double-count them.
const figureSize = computed<Size>(() => ({
  width: Math.max(MIN_FIGURE_SIZE, graphAreaSize.value?.width ?? 0),
  height: Math.max(MIN_FIGURE_SIZE, graphAreaSize.value?.height ?? 0),
  mode: 'resizable'
}))

// The fetch resolution follows the plotted pixel width (figure minus the horizontal axis margins),
// so the requested step matches the columns actually drawn. 0 holds the load until measured, and a
// width the margins would eat up counts as not measured.
const plotWidth = computed(() => {
  const width = graphAreaSize.value?.width ?? 0
  return width > CANVAS_MARGIN_HORIZONTAL ? Math.round(width - CANVAS_MARGIN_HORIZONTAL) : 0
})

const followsHostRange = computed(() => props.requestedTimeRange !== undefined)
const baseTimeRange = (): RequestedTimeRange => {
  if (props.requestedTimeRange !== undefined) {
    return { start: props.requestedTimeRange.start, end: props.requestedTimeRange.end }
  }
  if (props.timerange === undefined) {
    throw new Error('A graph figure needs either a timerange or a requested time range.')
  }
  return computeEpochTimeRange(props.timerange)
}

const requestedTimeRange = ref<RequestedTimeRange>(baseTimeRange())
const zoomSessionActive = ref(false)

const sourceKey = computed(() =>
  props.source.type === 'definition' ? props.source.internal : props.source.key
)
const graphDefinitions = computed(() => [{ internal: sourceKey.value }])
const binUnit = computed(() => (props.source.type === 'fetch' ? props.source.binUnit : null))
const timeAxis = computed(() =>
  binUnit.value === null ? continuousTimeAxis() : binnedTimeAxis(binUnit.value, getLocalTimeZone())
)

const { loads, reload } = useGraphData(
  () => graphDefinitions.value,
  () => requestedTimeRange.value,
  () => plotWidth.value,
  () => [DEFAULT_CONSOLIDATION_FN],
  () => props.combinationMode,
  {
    fetchGraph: (definition, params) =>
      props.source.type === 'definition'
        ? fetchGraphDataByDefinition(definition, params)
        : props.source.fetch(params),
    planFetchWindow: (range, canvasWidth) => timeAxis.value.planFetchWindow(range, canvasWidth)
  }
)
const load = computed(() => loads.value[0] ?? null)
const graph = computed(() => load.value?.graph ?? null)
const isLoading = computed(() => load.value?.isLoading ?? false)
const error = computed(() => load.value?.error ?? null)

// Held back so a quick load renders the figure directly, with no icon flashing over it first. A
// failure states itself through the notice below instead.
const showLoadingIcon = useDelayedFlag(
  () => isLoading.value && graph.value === null && error.value === null,
  LOADING_AFFORDANCE_DELAY_MS
)

const notice = useGraphNotice({
  error: () => error.value,
  isLoading: () => isLoading.value,
  partialErrors: () => load.value?.partialErrors ?? [],
  warnings: () => load.value?.warnings ?? []
})

const noDataNotice = useNoDataNotice()

// A refetch keeps the previous graph, whose emptiness answered the request before it.
const displayedNotice = computed(
  () =>
    notice.value ??
    (graph.value !== null && !isLoading.value && !hasPlottableData(graph.value.metrics)
      ? noDataNotice
      : null)
)

const refresh = () => {
  requestedTimeRange.value = baseTimeRange()
}
const timer = useTimer(refresh, REFRESH_INTERVAL_MS)
function startTimer(): void {
  if (!followsHostRange.value) {
    timer.start()
  }
}

// `start` alone would leave the backoff `reportFailure` scheduled, so stop first: the retry then
// resumes the normal cadence rather than the penalised one.
function onRetry(): void {
  reload(0)
  timer.stop()
  startTimer()
}

watch(isLoading, (loading) => {
  if (loading || zoomSessionActive.value || followsHostRange.value) {
    return
  }
  if (error.value === null) {
    timer.reportSuccess()
  } else {
    timer.reportFailure()
  }
})

// Both committed time-zoom and pan windows land here: fetch the window and suspend the
// refresh timer so a tick cannot yank the inspected window away; reset resumes it.
const onCommittedTimeRange = (range: RequestedTimeRange, kind: TimeRangeCommitKind) => {
  zoomSessionActive.value = true
  requestedTimeRange.value = committedTimeRange(requestedTimeRange.value, range, kind)
  timer.stop()
  emit('commitTimeRange', requestedTimeRange.value)
}

const baselineTimeRange = computed<TimeRange | undefined>(() => {
  const held = graph.value
  return held
    ? timeAxis.value.drawnTimeRange(held.answer.request, held.answer.dataTimeRange)
    : undefined
})

const drawnSamples = computed<SampleIndexRange | null>(() => {
  const held = graph.value
  const drawn = baselineTimeRange.value
  return held && drawn ? timeAxis.value.drawnSamples(drawn, held.answer.dataTimeRange) : null
})

const {
  viewValueRange,
  pendingTimeRange,
  inspectionActive,
  pinTime,
  onZoom,
  onPan,
  onReset,
  onPinCreate,
  clearPin,
  abandonInspection
} = useGraphInteraction(
  () => baselineTimeRange.value,
  () => props.showPin,
  () => requestedTimeRange.value,
  onCommittedTimeRange,
  () => graph.value?.answer.request,
  () => load.value?.failedTimeRange
)

const pinnedSample = computed<PinnedSample | null>(() => {
  const held = graph.value
  const drawn = baselineTimeRange.value
  return held && drawn
    ? pinnedSampleIn(props.showPin ? pinTime.value : null, drawn, held.answer.dataTimeRange)
    : null
})

// The widget owns its displayed window and draws at the fixed consolidation, so it builds the
// burger menu itself rather than being handed pre-loaded groups.
const {
  showBurgerMenu: burgerMenuVisible,
  burgerMenuGroups,
  triggerBurgerMenuAction
} = useBurgerMenu(
  () => props.addTo,
  () => props.showBurgerMenu,
  () => requestedTimeRange.value,
  () => DEFAULT_CONSOLIDATION_FN,
  () => viewValueRange.value
)

watch(
  () => [
    sourceKey.value,
    binUnit.value,
    props.combinationMode,
    JSON.stringify(props.timerange),
    followsHostRange.value
  ],
  () => {
    zoomSessionActive.value = false
    // The new window first, so a peak zoom ends with it rather than ahead of it.
    refresh()
    abandonInspection()
    // Stop first: a figure that starts following the host must not keep its own timer.
    timer.stop()
    startTimer()
  }
)

watch(
  () => props.requestedTimeRange,
  (range) => {
    if (range === undefined || sameRequestedTimeRange(range, requestedTimeRange.value)) {
      return
    }
    zoomSessionActive.value = false
    refresh()
    abandonInspection()
  },
  // Synchronous, so the new window is in place before useGraphData reacts to the same tick;
  // a deferred copy would fetch the old window first and then the new one.
  { flush: 'sync' }
)

const {
  hiddenMetricNames,
  hiddenLineNames,
  highlightedMetricNames,
  visibleMetrics,
  visibleHorizontalLines
} = useGraphVisibility(
  () => graph.value?.metrics ?? [],
  () => graph.value?.horizontalLines ?? []
)

const metrics = computed(() => graph.value?.metrics ?? [])
const valueResolution = ref<number | null>(null)

const onResetIntent = () => {
  onReset()
  if (!zoomSessionActive.value) {
    return
  }
  zoomSessionActive.value = false
  // Following the host, onReset has already committed the reset window, while the prop still
  // holds the zoomed one until the host echoes it back: refreshing would refetch that first.
  if (followsHostRange.value) {
    return
  }
  refresh()
  startTimer()
}

// The host's surroundings render the title (e.g. the dashboard widget frame); the graph
// time is shown by the header's GraphTimestamp, not by the renderer.
const graphOptions = computed((): GraphOptions => {
  const effectiveYAxis = deriveYAxis(graph.value?.metrics ?? [], props.yAxis ?? null)

  return {
    name: '',
    header: { title: null, show_graph_time: false },
    x_axis: null,
    y_axis: effectiveYAxis,
    font_size_pt: FONT_SIZE_PT
  }
})

const actionsShown = ref(false)

function setActionsShown(shown: boolean): void {
  actionsShown.value = shown
}

function highlightMetrics(names: string[]): void {
  highlightedMetricNames.value = names
}

// The marker stands above the plot, in the gap below the header, which is widened to fit it.
// With no header there is no gap and the frame clips it, so the figure reserves the room.
const headerShown = computed(
  () => props.showTimestamp || burgerMenuVisible.value || actionsShown.value
)

// While the actions show nothing, the header is hidden, not removed: they stay mounted to say
// when they do. `slots` is not reactive, so it is read on each render.
function hasHeader(): boolean {
  return headerShown.value || slots['header-actions'] !== undefined
}

onMounted(() => {
  startTimer()
})

onBeforeUnmount(() => {
  timer.stop()
})
</script>

<template>
  <div
    class="graphing-graph-figure"
    :class="{
      'graphing-graph-figure--with-margin': showMargin,
      'graphing-graph-figure--pin-overhang': showPin && !headerShown
    }"
  >
    <div
      v-if="graph && hasHeader()"
      v-show="headerShown"
      class="graphing-graph-figure__header"
      :class="{ 'graphing-graph-figure__header--pin-gap': showPin }"
    >
      <GraphTimestamp v-if="showTimestamp && baselineTimeRange" :time-range="baselineTimeRange" />
      <div class="graphing-graph-figure__header-end">
        <slot
          name="header-actions"
          :metrics="metrics"
          :time-range="requestedTimeRange"
          :set-shown="setActionsShown"
          :highlight="highlightMetrics"
        />
        <GraphBurgerMenu
          v-if="burgerMenuVisible"
          :aria-label="_t('Action menu')"
          :groups="burgerMenuGroups"
          @do-action="triggerBurgerMenuAction"
        />
      </div>
    </div>
    <!-- Rendered before any data: the first load waits for its measured width. -->
    <div
      ref="graphAreaDiv"
      class="graphing-graph-figure__graph"
      :class="{ 'graphing-graph-figure__graph--pinnable': showPin }"
    >
      <!-- Initial load only: while a refetch is pending the held data stays rendered. -->
      <CmkIcon
        v-if="showLoadingIcon"
        name="load-graph"
        size="xlarge"
        class="graphing-graph-figure__loading-icon"
      />
      <TimeSeriesGraph
        v-if="graph && baselineTimeRange"
        :view_time_range="baselineTimeRange"
        :data_time_range="graph.answer.dataTimeRange"
        :metrics="visibleMetrics"
        :horizontal_lines="visibleHorizontalLines"
        :shaded_regions="graph?.shadedRegions ?? []"
        :value-range="viewValueRange"
        zoom-mode="time"
        :size="figureSize"
        :bin-unit="timeAxis.binUnit"
        :min-time-range="timeAxis.minSpan(null, graph.answer.dataTimeRange)"
        :min-value-range="null"
        :inspecting="inspectionActive"
        reset-icon-only
        :pan-enabled="true"
        :zoom-enabled="true"
        :pin-enabled="showPin"
        :pin-time="pinTime"
        :pending-time-range="pendingTimeRange"
        :consolidation-function="DEFAULT_CONSOLIDATION_FN"
        :show-time-axis="showTimeAxis"
        :show-value-axis="showValueAxis"
        :min-value-axis-width="minValueAxisWidth"
        :options="graphOptions"
        :highlighted-metric-names="highlightedMetricNames"
        :metric-title="metricTitle"
        @zoom="onZoom"
        @pan="onPan"
        @reset="onResetIntent"
        @pin-create="onPinCreate"
        @pin-action="clearPin"
        @update:value-resolution="valueResolution = $event"
      />
      <CmkSurfaceNotice
        v-if="displayedNotice"
        v-bind="displayedNotice"
        class="graphing-graph-figure__notice"
        @retry="onRetry"
      />
    </div>
    <template v-if="graph">
      <GraphLegendCompact
        v-if="legend === 'compact'"
        :metrics="metrics"
        :horizontal-lines="graph.horizontalLines"
        :shaded-regions="graph.shadedRegions"
        :hidden-metric-names="hiddenMetricNames"
        :hidden-line-names="hiddenLineNames"
        @update:hidden-metric-names="hiddenMetricNames = $event"
        @update:hidden-line-names="hiddenLineNames = $event"
        @hover-metrics="highlightedMetricNames = $event"
      />
      <GraphLegend
        v-else-if="legend === 'extended'"
        :metrics="metrics"
        :horizontal-lines="graph.horizontalLines"
        :shaded-regions="graph.shadedRegions"
        :hidden-metric-names="hiddenMetricNames"
        :hidden-line-names="hiddenLineNames"
        :value-resolution="valueResolution"
        :axis-unit="graphOptions.y_axis?.unit ?? null"
        :drawn-samples="drawnSamples"
        :pinned-sample="pinnedSample"
        :pinned-date-row="showPin"
        @update:hidden-metric-names="hiddenMetricNames = $event"
        @update:hidden-line-names="hiddenLineNames = $event"
        @hover-metrics="highlightedMetricNames = $event"
        @remove-pin="clearPin"
      />
    </template>
  </div>
</template>

<style scoped>
.graphing-graph-figure {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  position: relative;

  /* The modifiers below pad this box, which fills its container exactly. */
  box-sizing: border-box;
}

.graphing-graph-figure__loading-icon,
.graphing-graph-figure__notice {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
}

.graphing-graph-figure__notice {
  max-width: 100%;
}

.graphing-graph-figure__header {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  padding: var(--spacing) var(--dimension-5) 0 var(--dimension-5);
  margin-bottom: var(--dimension-4);
}

.graphing-graph-figure__header--pin-gap {
  margin-bottom: var(--dimension-5);
}

.graphing-graph-figure__header-end {
  display: flex;
  align-items: center;
  gap: var(--dimension-4);
  margin-left: auto;
}

.graphing-graph-figure__graph {
  flex: 1 1 auto;
  min-height: var(--graphing-graph-figure-graph-min-height, 0);
  overflow: hidden;

  /* The box the loading icon and the notice centre on. */
  position: relative;
}

.graphing-graph-figure__graph--pinnable {
  overflow: visible;
}

.graphing-graph-figure--with-margin {
  padding: var(--dimension-3);
}

/* Declared after the margin so the overhang keeps the top edge it needs for the marker. */
.graphing-graph-figure--pin-overhang {
  padding-top: var(--dimension-5);
}
</style>
