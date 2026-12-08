<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { AddTo, YAxis } from 'cmk-shared-typing/typescript/cmk_time_series_graph'
import type {
  CustomGraphDesignerMode,
  TitleMacroGroup
} from 'cmk-shared-typing/typescript/custom_graph_designer'
import CmkIcon from 'cmk-ui-library/components/CmkIcon'
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import CmkSurfaceNotice from 'cmk-ui-library/components/CmkSurfaceNotice.vue'
import CmkTabs, { CmkTab, CmkTabContent } from 'cmk-ui-library/components/CmkTabs'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { useResizeObserver } from 'cmk-ui-library/lib/useResizeObserver'
import { computed, nextTick, ref, watch } from 'vue'

import { useGlobalRefresh } from '../../GlobalTimePicker/globalTimeState'
import GraphPanel from '../../components/GraphPanel.vue'
import {
  clippedToNavigableTime,
  navigableBounds
} from '../../components/TimeSeriesGraph/interaction/timeBounds'
import { deriveYAxis } from '../../components/TimeSeriesGraph/yAxis'
import type { ConsolidationFn } from '../../components/consolidation'
import GraphLegend from '../../components/legend/GraphLegend.vue'
import { useBrushSnapshot } from '../../composables/useBrushSnapshot'
import { useGlobalPin } from '../../composables/useGlobalPin'
import {
  type GraphNoticeDescriptor,
  hasPlottableData,
  useGraphNotice,
  useNoDataNotice
} from '../../composables/useGraphNotice'
import { useLocalTimeRange } from '../../composables/useLocalTimeRange'
import { useRequestedTimeRange } from '../../composables/useRequestedTimeRange'
import type {
  PanelKey,
  PinnedSample,
  RequestedTimeRange,
  SampleIndexRange,
  TimeRange,
  TimeRangeCommitKind
} from '../../types'
import { sameRequestedTimeRange } from '../../utils/timeRange'
import type { CustomGraphMetric, CustomGraphOptions } from '../api'
import {
  type CalculationPlacement,
  MetricsCalculationSlideout,
  MetricsCalculationView,
  type RefVisibility
} from '../calculation'
import { useCustomGraphData } from '../composables/useCustomGraphData'
import { useDeleteConfirmation } from '../composables/useDeleteConfirmation'
import type { GraphItemsStore } from '../composables/useGraphItems'
import { useItemValidation } from '../composables/useItemValidation'
import type { FormulaDraft, ItemId } from '../types'
import type { RowIssue } from '../validation'
import { yAxisUnitOf } from '../yAxisUnit'
import AppearanceTable from './AppearanceTable.vue'
import DeleteConfirmationPopup from './DeleteConfirmationPopup.vue'
import DesignerSettings from './DesignerSettings.vue'
import MetricsTable from './MetricsTable.vue'

/** Fallback until the container is measured (e.g. non-DOM test environments). */
const DEFAULT_FIGURE_WIDTH = 1000

const {
  store,
  graphOptions,
  title,
  graphName,
  mode,
  calculationPlacement,
  thresholds,
  telemetryMetricsAvailable,
  createServicesAvailable,
  telemetryMetricsDefaultTitle,
  titleMacros,
  issuesByRow,
  timeRange,
  isEmbedded = false
} = defineProps<{
  store: GraphItemsStore
  graphOptions: CustomGraphOptions
  title: string
  graphName: string
  mode: CustomGraphDesignerMode
  calculationPlacement: CalculationPlacement
  thresholds: { warning: string; critical: string }
  telemetryMetricsAvailable: boolean
  createServicesAvailable: boolean
  telemetryMetricsDefaultTitle: string
  titleMacros: TitleMacroGroup[]
  issuesByRow: ReadonlyMap<ItemId, RowIssue[]>
  /** If provided, keeps the preview to this range instead of the page's time picker. */
  timeRange?: RequestedTimeRange | undefined
  /**
   * Embeds the designer in another workflow: the preview is for display only (no clicks, focus
   * or keys) and has no header, and the metrics table is compact.
   */
  isEmbedded?: boolean
}>()

const emit = defineEmits<{
  'update-graph-options': [graphOptions: CustomGraphOptions]
}>()

const displaySettings = defineModel<boolean>('displaySettings', { default: false })

const { _t } = usei18n()

const { validItems } = useItemValidation(store.items)

const consolidationFn = ref<ConsolidationFn>('max')
const PREVIEW_PANEL_KEY: PanelKey = 0
// The app seeds the global time range from the configured default before we mount.
const { requestedTimeRange, setRequestedTimeRange, rangeChange } =
  timeRange === undefined ? useRequestedTimeRange() : useLocalTimeRange(timeRange)
watch(
  () => timeRange,
  (range, previous) => {
    // A new object with the same range is no new range: the zoom stands.
    if (
      range !== undefined &&
      (previous === undefined || !sameRequestedTimeRange(range, previous))
    ) {
      // Not from the time picker, but tagged like it so the panel ends its zoom instead of
      // ignoring the range as its own commit.
      setRequestedTimeRange(range, 'time_picker')
    }
  }
)

const brush = useBrushSnapshot<{ metrics: CustomGraphMetric[]; dataTimeRange: TimeRange }>({
  getNow: () => Math.floor(Date.now() / 1000),
  getRequestedTimeRange: () => requestedTimeRange.value
})

function onPanelTimeRange(requested: RequestedTimeRange, kind: TimeRangeCommitKind): void {
  const range = clippedToNavigableTime(requested, navigableBounds())
  brush.onRangeCommitted(range, kind)
  setRequestedTimeRange(range, PREVIEW_PANEL_KEY)
}

const hiddenMetricNames = ref<string[]>([])
const hiddenLineNames = ref<string[]>([])
const highlightedMetricNames = ref<string[]>([])
const valueResolution = ref<number | null>(null)
const drawnSamples = ref<SampleIndexRange | null>(null)
const pinnedSample = ref<PinnedSample | null>(null)
const { clearPin } = useGlobalPin()

const graphContainer = ref<HTMLElement | null>(null)
const figureWidth = ref(DEFAULT_FIGURE_WIDTH)
const { observe } = useResizeObserver((entries) => {
  const width = entries[0]!.contentBoxSize![0]!.inlineSize
  if (width > 0) {
    figureWidth.value = Math.round(width)
  }
})
observe(graphContainer)

const data = useCustomGraphData({
  getItems: () => validItems.value,
  getGraphOptions: () => graphOptions,
  getRequestedTimeRange: () => requestedTimeRange.value,
  getConsolidationFn: () => consolidationFn.value,
  getFigureWidth: () => figureWidth.value,
  getOverviewRange: () => (mode === 'view' ? brush.requestedDomain.value : null),
  // Edit mode fetches hidden rows too, so the appearance table can show their stats.
  getFetchHidden: () => mode === 'edit'
})

const hiddenSourceIds = computed(
  () => new Set(store.items.value.filter((item) => !item.visible).map((item) => item.id))
)
/** The fetched series minus the ones whose source row is hidden — only these are drawn. */
const drawnMetrics = computed(() =>
  data.metrics.value.filter((metric) => !hiddenSourceIds.value.has(metric.source_id))
)
watch(
  () => data.overview.value,
  (overview) => {
    if (overview !== undefined) {
      brush.onOverviewFetched({
        requestedDomain: overview.requestedTimeRange,
        drawnDomain: overview.viewTimeRange,
        data: { metrics: overview.metrics, dataTimeRange: overview.dataTimeRange }
      })
    }
  }
)

const drawnBrushSnapshot = computed(() => {
  const snapshot = brush.snapshot.value
  if (snapshot === null) {
    return undefined
  }
  return {
    ...snapshot,
    data: {
      ...snapshot.data,
      metrics: snapshot.data.metrics.filter(
        (metric) => !hiddenSourceIds.value.has(metric.source_id)
      )
    }
  }
})

const fetchNotice = useGraphNotice({
  error: () => data.error.value,
  isLoading: () => data.isLoading.value,
  partialErrors: () => data.partialErrors.value,
  warnings: () => data.warnings.value
})

const noDataNotice = useNoDataNotice()

// A graph nobody has added a source to yet: the preview draws an empty frame, and this says what
// to do with it.
const emptyStateNotice = computed<GraphNoticeDescriptor | null>(() =>
  store.items.value.length === 0
    ? {
        variant: 'info',
        message: _t('No metrics added'),
        description: _t('Add a source to visualize your data')
      }
    : null
)

// A failed fetch outranks the empty state. The two barely overlap - with no rows there is no fetch
// to fail - but which wins should be stated rather than left to that coincidence. Emptiness comes
// last, and reads the fetched series rather than the drawn ones: a source the user switched off is
// not the backend having nothing to say.
const previewNotice = computed(
  () =>
    fetchNotice.value ??
    emptyStateNotice.value ??
    (data.isLoading.value || hasPlottableData(data.metrics.value) ? null : noDataNotice)
)

const { pauseRefresh } = useGlobalRefresh()
watch(
  () => mode,
  (newMode) => {
    if (newMode === 'edit') {
      hiddenMetricNames.value = []
      hiddenLineNames.value = []
    }
    highlightedMetricNames.value = []
    data.refetch()
  }
)

const hasBlockingIssues = computed(() => issuesByRow.size > 0)

type Tab = 'appearance' | 'metrics'
const activeTab = ref<Tab>('metrics')
const TABS: { id: Tab; label: TranslatedString }[] = [
  { id: 'appearance', label: _t('Graph appearance') },
  { id: 'metrics', label: _t('Metrics selection') }
]

function onTabChange(value: string | number): void {
  if (value === 'appearance' || value === 'metrics') {
    activeTab.value = value
  }
}

/** null closes the calculation; `editing` names the calculation to load, or null for a fresh form. */
const calculation = ref<{ editing: ItemId | null } | null>(null)
const inlineCalculation = computed(() =>
  calculationPlacement === 'inline' ? calculation.value : null
)
let calculationOpener: HTMLElement | null = null
const metricsTable = ref<InstanceType<typeof MetricsTable> | null>(null)

function openCalculation(editing: ItemId | null): void {
  calculationOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  calculation.value = { editing }
}

function closeCalculation(): void {
  calculation.value = null
  const opener = calculationOpener
  calculationOpener = null
  void nextTick(() => {
    if (opener?.isConnected === false) {
      metricsTable.value?.focusAddCalculation()
    } else if (calculationPlacement === 'inline') {
      // The slideout placement restores the focus to the opener itself.
      opener?.focus()
    }
  })
}

defineExpose({ closeCalculation })

function applyRefVisibility(refVisibility: RefVisibility): void {
  if (refVisibility !== null) {
    store.setVisibility(refVisibility.ids, refVisibility.visible)
  }
}

function onCalculationAdd(draft: FormulaDraft, refVisibility: RefVisibility): void {
  store.addFormula(draft)
  applyRefVisibility(refVisibility)
}

function onCalculationUpdate(id: ItemId, draft: FormulaDraft, refVisibility: RefVisibility): void {
  store.updateFormula(id, draft)
  applyRefVisibility(refVisibility)
}

const calculationDelete = useDeleteConfirmation(store, () => data.resolvedTitles.value)

function onSettingsUpdate(newGraphOptions: CustomGraphOptions): void {
  emit('update-graph-options', newGraphOptions)
  displaySettings.value = false
}

const yAxis = computed<YAxis | null>(() => {
  const unit = yAxisUnitOf(graphOptions)
  const range = graphOptions.explicit_vertical_range
  const verticalRange =
    range.type === 'fixed' ? { type: 'fixed' as const, min: range.lower, max: range.upper } : null
  if (unit === null && verticalRange === null) {
    return null
  }
  return {
    ...(unit === null ? {} : { unit }),
    ...(verticalRange === null ? {} : { vertical_range: verticalRange })
  }
})

// The same derivation GraphPanel runs on the props below, so the table and the legend print in
// whatever the preview ends up labelling its axis in.
const axisUnit = computed(() => deriveYAxis(drawnMetrics.value, yAxis.value)?.unit ?? null)

const addTo = computed<AddTo | null>(() =>
  data.internal.value === null
    ? null
    : {
        type: 'custom_graph',
        specification: { graph_type: 'custom', id: graphName },
        internal: data.internal.value
      }
)
</script>

<template>
  <div ref="graphContainer" class="graphing-designer-body">
    <DesignerSettings
      v-model:open="displaySettings"
      :graph-options="graphOptions"
      @update-settings="onSettingsUpdate"
    />

    <div class="graphing-designer-body__preview-container" :inert="isEmbedded">
      <GraphPanel
        v-model:hidden-metric-names="hiddenMetricNames"
        v-model:hidden-line-names="hiddenLineNames"
        v-model:highlighted-metric-names="highlightedMetricNames"
        class="graphing-designer-body__preview"
        :metrics="drawnMetrics"
        :answer="data.answer.value"
        :failed-time-range="data.failedTimeRange.value"
        :horizontal-lines="data.horizontalLines.value"
        :requested-time-range="requestedTimeRange"
        :panel-key="PREVIEW_PANEL_KEY"
        :range-change="rangeChange"
        :y-axis="yAxis"
        :title="title"
        :show-title="!isEmbedded"
        :show-timestamp="!isEmbedded"
        :figure-width="figureWidth"
        :figure-height="200"
        :show-legend="false"
        :interaction="{
          brush: mode === 'view' ? 'enabled' : 'disabled',
          burger: mode === 'view' ? 'enabled' : 'disabled',
          hover: isEmbedded ? 'disabled' : 'enabled',
          panning: isEmbedded ? 'disabled' : 'enabled',
          zoom: isEmbedded ? 'disabled' : 'enabled',
          pin: isEmbedded ? 'disabled' : 'enabled'
        }"
        :brush-snapshot="drawnBrushSnapshot"
        :add-to="addTo"
        @update:requested-time-range="onPanelTimeRange"
        @update:value-resolution="valueResolution = $event"
        @update:drawn-samples="drawnSamples = $event"
        @update:pinned-sample="pinnedSample = $event"
        @inspect="pauseRefresh"
      >
        <template #notice>
          <CmkSurfaceNotice
            v-if="previewNotice"
            v-bind="previewNotice"
            class="graphing-designer-body__notice"
            @retry="data.refetch()"
          />
        </template>
      </GraphPanel>
    </div>

    <slot name="alerts" />

    <div class="graphing-designer-body__scroll-region">
      <GraphLegend
        v-if="mode === 'view'"
        v-model:hidden-metric-names="hiddenMetricNames"
        v-model:hidden-line-names="hiddenLineNames"
        fill-height
        :metrics="drawnMetrics"
        :horizontal-lines="data.horizontalLines.value"
        :consolidation-fn="consolidationFn"
        :value-resolution="valueResolution"
        :axis-unit="axisUnit"
        :drawn-samples="drawnSamples"
        :pinned-sample="pinnedSample"
        @hover-metrics="highlightedMetricNames = $event"
        @remove-pin="clearPin"
      />

      <template v-else>
        <MetricsCalculationView
          v-if="inlineCalculation !== null"
          :editing="inlineCalculation.editing"
          :items="validItems"
          :next-id="store.nextId.value"
          :next-color="store.nextColor.value"
          @add="onCalculationAdd"
          @update="onCalculationUpdate"
          @delete="(id) => calculationDelete.request([id])"
          @close="closeCalculation"
        />

        <CmkTabs
          v-show="inlineCalculation === null"
          class="graphing-designer-body__tabs"
          :model-value="activeTab"
          :unmount-on-hide="false"
          @update:model-value="onTabChange"
        >
          <template #tabs>
            <CmkTab v-for="tab in TABS" :id="tab.id" :key="tab.id">
              <span class="graphing-designer-body__tab-label">
                <span
                  v-if="tab.id === 'metrics' && hasBlockingIssues"
                  class="graphing-designer-body__tab-icon"
                >
                  <CmkIcon name="inline-error" size="large" aria-hidden="true" />
                </span>
                <span v-else-if="activeTab === tab.id" class="graphing-designer-body__tab-icon">
                  <CmkMultitoneIcon name="checkmark" primary-color="font" size="small" />
                </span>
                {{ tab.label }}
              </span>
            </CmkTab>
          </template>
          <template #tab-contents>
            <CmkTabContent id="appearance" class="graphing-designer-body__tab-panel">
              <AppearanceTable
                :store="store"
                :metrics-by-source="data.metricsBySource.value"
                :resolved-titles="data.resolvedTitles.value"
                :value-resolution="valueResolution"
                :axis-unit="axisUnit"
                :drawn-samples="drawnSamples"
                @hover-metrics="highlightedMetricNames = $event"
              />
            </CmkTabContent>
            <CmkTabContent id="metrics" class="graphing-designer-body__tab-panel">
              <MetricsTable
                ref="metricsTable"
                :store="store"
                :thresholds="thresholds"
                :telemetry-metrics-available="telemetryMetricsAvailable"
                :create-services-available="createServicesAvailable"
                :telemetry-metrics-default-title="telemetryMetricsDefaultTitle"
                :title-macros="titleMacros"
                :issues-by-row="issuesByRow"
                :resolved-titles="data.resolvedTitles.value"
                :metrics-by-source="data.metricsBySource.value"
                :is-compact="isEmbedded"
                @add-calculation="openCalculation(null)"
                @edit-calculation="openCalculation($event)"
                @hover-metrics="highlightedMetricNames = $event"
              />
            </CmkTabContent>
          </template>
        </CmkTabs>
      </template>
    </div>

    <template v-if="mode === 'edit'">
      <MetricsCalculationSlideout
        v-if="calculationPlacement === 'slideout'"
        :open="calculation !== null"
        :editing="calculation?.editing ?? null"
        :items="validItems"
        :next-id="store.nextId.value"
        :next-color="store.nextColor.value"
        @add="onCalculationAdd"
        @update="onCalculationUpdate"
        @delete="(id) => calculationDelete.request([id])"
        @close="closeCalculation"
      />

      <DeleteConfirmationPopup
        v-if="calculationDelete.pending.value !== null"
        open
        :pending="calculationDelete.pending.value"
        @confirm="calculationDelete.confirm()"
        @close="calculationDelete.cancel()"
      />
    </template>
  </div>
</template>

<style scoped>
.graphing-designer-body {
  display: flex;
  flex-direction: column;
  flex: 0 1 auto;
  min-height: 0;
  gap: var(--dimension-6);
  padding: var(--dimension-7);
  background: var(--ux-theme-3);
  border-radius: var(--border-radius);
}

.graphing-designer-body__preview-container {
  position: relative;
  flex-shrink: 0;
}

.graphing-designer-body__preview {
  flex-shrink: 0;
}

.graphing-designer-body__notice {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  max-width: 100%;
}

.graphing-designer-body__scroll-region {
  display: flex;
  flex-direction: column;
  flex: 0 1 auto;
  min-height: 12rem;
}

.graphing-designer-body__tabs {
  flex: 0 1 auto;
  min-height: 0;
}

.graphing-designer-body__tab-panel:not([hidden]) {
  display: flex;
  flex-direction: column;
  flex: 0 1 auto;
  min-height: 0;
  background: var(--ux-theme-2);
}

.graphing-designer-body__tab-label {
  display: flex;
  align-items: center;
  gap: var(--dimension-3);
}

.graphing-designer-body__tab-icon {
  display: flex;
  line-height: 0;
}

@media (height < 945px) {
  .graphing-designer-body {
    flex-shrink: 0;
  }
}
</style>
