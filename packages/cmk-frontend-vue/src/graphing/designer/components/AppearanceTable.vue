<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { ColumnDef } from '@tanstack/vue-table'
import CmkScrollContainer from 'cmk-ui-library/components/CmkScrollContainer.vue'
import CmkTruncateText from 'cmk-ui-library/components/CmkTruncateText.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed, ref, watch } from 'vue'

import EditableTable from '@/monitoring/shared/components/EditableTable.vue'
import BaseCell from '@/monitoring/shared/components/cell/BaseCell.vue'
import CollapsibleCell from '@/monitoring/shared/components/cell/CollapsibleCell.vue'
import ColorPickerCell from '@/monitoring/shared/components/cell/ColorPickerCell.vue'
import DragHandleCell from '@/monitoring/shared/components/cell/DragHandleCell.vue'
import DropdownCell from '@/monitoring/shared/components/cell/DropdownCell.vue'
import SwitchCell from '@/monitoring/shared/components/cell/SwitchCell.vue'
import VisibilityCell from '@/monitoring/shared/components/cell/VisibilityCell.vue'

import MetricAttributesTable from '../../components/MetricAttributesTable.vue'
import type { Metric, UnitFormat } from '../../components/TimeSeriesGraph'
import { type MetricStats, metricStats } from '../../components/legend/legendUtils'
import { attributesOf, hasAttributes } from '../../components/metricAttributes'
import { orderMetricsTopToBottom } from '../../components/metricOrder'
import type { SampleIndexRange } from '../../types'
import { type GraphItemsStore, retainKnownRows } from '../composables/useGraphItems'
import { useRowLabels } from '../composables/useRowLabels'
import type { DesignerItem } from '../drafts'
import { type ItemId, isSingleLine, parseLineType } from '../types'
import AutomaticColorCell from './AutomaticColorCell.vue'
import StatsCells from './StatsCells.vue'

const {
  store,
  metricsBySource,
  resolvedTitles,
  valueResolution = null,
  axisUnit = null,
  drawnSamples = null
} = defineProps<{
  store: GraphItemsStore
  /** Fetched series per data-source row, for the live-data columns. */
  metricsBySource: Map<ItemId, Metric[]>
  /** The title each row resolved to in the last fetch; rows that resolved to none are absent. */
  resolvedTitles: ReadonlyMap<ItemId, string>
  /** Value-axis resolution of the preview graph; stats print at least this precisely. */
  valueResolution?: number | null
  /** The unit the preview labels its value axis in; null leaves each series in its own unit. */
  axisUnit?: UnitFormat | null
  drawnSamples?: SampleIndexRange | null
}>()

const emit = defineEmits<{
  /** The series the hovered element stands for. */
  hoverMetrics: [names: string[]]
}>()

const { _t } = usei18n()
const { sourceTypeLabel, lineStyleSuggestions, lineStyleLabel } = useRowLabels()

const columns: ColumnDef<DesignerItem>[] = [
  { id: 'drag', header: '', meta: { justify: 'center' } },
  { id: 'visibility', header: '', meta: { justify: 'center' } },
  { id: 'id', header: _t('ID'), meta: { justify: 'left' } },
  { id: 'source', header: _t('Source'), meta: { justify: 'left' } },
  { id: 'color', header: _t('Color'), meta: { justify: 'center' } },
  { id: 'title', header: _t('Title'), minSize: 200, meta: { stretch: true } },
  { id: 'line_style', header: _t('Line style'), meta: { justify: 'left' } },
  { id: 'mirrored', header: _t('Mirrored'), meta: { justify: 'center' } },
  { id: 'min', header: _t('Min'), meta: { justify: 'right' } },
  { id: 'avg', header: _t('Average'), meta: { justify: 'right' } },
  { id: 'max', header: _t('Max'), meta: { justify: 'right' } },
  { id: 'last', header: _t('Last'), meta: { justify: 'right' } }
]

const colorColumnIndex = columns.findIndex((column) => column.id === 'color')

const expandedRows = ref<Record<string, boolean>>({})

function isExpanded(row: DesignerItem): boolean {
  return !isSingleLine(row) && (expandedRows.value[row.id] ?? true)
}

watch(
  () => store.items.value,
  (rows) => {
    expandedRows.value = retainKnownRows(expandedRows.value, rows)
  }
)

/** Second expansion level: the attributes of a single resolved series. */
const expandedSeries = ref<Record<string, boolean>>({})

/** Row-qualified in case metric names stop being unique per response. */
function seriesKey(rowId: ItemId, metric: Metric): string {
  return `${rowId}:${metric.metadata.name}`
}

/** Guards an expanded row whose series came back without attributes. */
function showsAttributes(rowId: ItemId, metric: Metric): boolean {
  return hasAttributes(metric) && expandedSeries.value[seriesKey(rowId, metric)] === true
}

/** Row stats are only attributable when the row produced exactly one series. */
const statsBySource = computed(() => {
  const stats = new Map<ItemId, MetricStats>()
  for (const [id, series] of metricsBySource) {
    if (series.length === 1) {
      stats.set(id, metricStats(series[0]!, valueResolution, axisUnit, drawnSamples))
    }
  }
  return stats
})

/** Per source: its resolved lines in legend order, each with pre-formatted stats. */
const linesBySource = computed(() => {
  const out = new Map<ItemId, { metric: Metric; stats: MetricStats }[]>()
  for (const [id, series] of metricsBySource) {
    out.set(
      id,
      orderMetricsTopToBottom([...series]).map((metric) => ({
        metric,
        stats: metricStats(metric, valueResolution, axisUnit, drawnSamples)
      }))
    )
  }
  return out
})

/** A hidden row is fetched but not drawn, so highlighting it would dim the plot for nothing. */
function onRowHover(row: DesignerItem | null): void {
  if (row === null || !row.visible) {
    emit('hoverMetrics', [])
    return
  }
  emit(
    'hoverMetrics',
    (linesBySource.value.get(row.id) ?? []).map((entry) => entry.metric.metadata.name)
  )
}

const hoveredSeries = ref<string | null>(null)

function onSeriesHover(row: DesignerItem, metric: Metric | null): void {
  hoveredSeries.value = metric === null ? null : seriesKey(row.id, metric)
  emit('hoverMetrics', metric === null || !row.visible ? [] : [metric.metadata.name])
}

function onLineStyleChange(row: DesignerItem, value: string | null): void {
  const lineType = parseLineType(value)
  if (lineType !== undefined) {
    store.patch(row.id, { line_type: lineType })
  }
}
</script>

<template>
  <CmkScrollContainer height="auto" max-height="none" class="graphing-appearance-table">
    <EditableTable
      :rows="[...store.items.value]"
      :columns="columns"
      :get-row-key="(row: DesignerItem) => row.id"
      :is-row-expanded="isExpanded"
      @reorder="(from: number, to: number) => store.move(from, to)"
      @row-hover="onRowHover"
    >
      <template #row="{ row }">
        <DragHandleCell column-id="drag" vertical-align="middle" />
        <VisibilityCell
          column-id="visibility"
          vertical-align="middle"
          :model-value="row.visible"
          @update:model-value="store.setVisibility([row.id], $event)"
        />
        <BaseCell column-id="id" vertical-align="middle" no-wrap>{{ row.id }}</BaseCell>
        <BaseCell column-id="source" vertical-align="middle" no-wrap>{{
          sourceTypeLabel(row.type)
        }}</BaseCell>
        <ColorPickerCell
          v-if="isSingleLine(row)"
          column-id="color"
          vertical-align="middle"
          :model-value="row.color"
          @update:model-value="store.patch(row.id, { color: $event })"
        />
        <AutomaticColorCell v-else />
        <BaseCell
          v-if="isSingleLine(row)"
          column-id="title"
          vertical-align="middle"
          no-wrap
          class="graphing-appearance-table__title"
        >
          <CmkTruncateText
            :text="untranslated(resolvedTitles.get(row.id) ?? row.title)"
            :suffix-count="10"
          />
        </BaseCell>
        <CollapsibleCell
          v-else
          column-id="title"
          vertical-align="middle"
          class="graphing-appearance-table__title"
          :expanded="isExpanded(row)"
          @update:expanded="expandedRows = { ...expandedRows, [row.id]: $event }"
        >
          <CmkTruncateText
            :text="untranslated(resolvedTitles.get(row.id) ?? row.title)"
            :suffix-count="10"
          />
        </CollapsibleCell>
        <DropdownCell
          column-id="line_style"
          vertical-align="middle"
          :model-value="row.line_type"
          :options="lineStyleSuggestions"
          :label="lineStyleLabel"
          @update:model-value="onLineStyleChange(row, $event)"
        />
        <SwitchCell
          column-id="mirrored"
          vertical-align="middle"
          :model-value="row.mirrored"
          @update:model-value="store.patch(row.id, { mirrored: $event })"
        />
        <StatsCells :stats="statsBySource.get(row.id)" />
      </template>

      <template #expansion="{ row }">
        <template
          v-for="entry in linesBySource.get(row.id) ?? []"
          :key="entry.metric.metadata.name"
        >
          <tr
            class="graphing-appearance-table__expanded-row"
            :class="{
              'graphing-appearance-table__series--hovered':
                hoveredSeries === seriesKey(row.id, entry.metric)
            }"
            @mouseenter="onSeriesHover(row, entry.metric)"
            @mouseleave="onSeriesHover(row, null)"
          >
            <td :colspan="colorColumnIndex" />
            <BaseCell column-id="color" vertical-align="middle">
              <span
                class="graphing-appearance-table__color-swatch"
                :style="{ background: entry.metric.metadata.color }"
              />
            </BaseCell>
            <CollapsibleCell
              v-if="hasAttributes(entry.metric)"
              column-id="title"
              vertical-align="middle"
              class="graphing-appearance-table__title"
              :expanded="expandedSeries[seriesKey(row.id, entry.metric)] === true"
              @update:expanded="
                expandedSeries = {
                  ...expandedSeries,
                  [seriesKey(row.id, entry.metric)]: $event
                }
              "
            >
              <CmkTruncateText
                :text="untranslated(entry.metric.metadata.title)"
                :suffix-count="10"
              />
            </CollapsibleCell>
            <BaseCell
              v-else
              column-id="title"
              vertical-align="middle"
              no-wrap
              class="graphing-appearance-table__title"
            >
              <CmkTruncateText
                :text="untranslated(entry.metric.metadata.title)"
                :suffix-count="10"
              />
            </BaseCell>
            <td :colspan="2" />
            <StatsCells :stats="entry.stats" />
          </tr>
          <tr
            v-if="showsAttributes(row.id, entry.metric)"
            :class="{
              'graphing-appearance-table__series--hovered':
                hoveredSeries === seriesKey(row.id, entry.metric)
            }"
            @mouseenter="onSeriesHover(row, entry.metric)"
            @mouseleave="onSeriesHover(row, null)"
          >
            <td :colspan="columns.length" class="graphing-appearance-table__attributes">
              <MetricAttributesTable :attributes="attributesOf(entry.metric)" />
            </td>
          </tr>
        </template>
      </template>

      <template #empty-state>
        {{ _t('This graph has no data sources yet.') }}
      </template>
    </EditableTable>
  </CmkScrollContainer>
</template>

<style scoped>
.graphing-appearance-table {
  flex: 0 1 auto;
  min-height: 0;
}

/* Enable automatic truncation of all titles:
   max-width: 0 keeps the title out of the table's width, so it truncates to the space left. */
.graphing-appearance-table__title {
  max-width: 0;
  min-width: 120px;
}

/* BaseCell's content is a flex item, which would not shrink below the full title.
   Keep this rule flat: a nested :deep() would compile to a selector that never matches. */
/* stylelint-disable-next-line selector-pseudo-class-no-unknown, checkmk/vue-bem-naming-convention */
.graphing-appearance-table__title :deep(.monitoring-base-cell__plain) {
  min-width: 0;
}

/* stylelint-disable-next-line selector-pseudo-class-no-unknown */
.graphing-appearance-table__expanded-row :deep(td) {
  background-color: var(--ux-theme-3);
}

.graphing-appearance-table__attributes {
  padding: var(--dimension-4) var(--dimension-4) var(--dimension-5) var(--dimension-8);
  background-color: var(--ux-theme-3);
}

/* Direct cells only: the nested attribute table keeps its own row hover. */
/* stylelint-disable-next-line selector-pseudo-class-no-unknown */
.graphing-appearance-table__series--hovered > :deep(td) {
  background-image: linear-gradient(
    var(--background-hover-layer-neutral),
    var(--background-hover-layer-neutral)
  );
}

.graphing-appearance-table__color-swatch {
  display: inline-block;
  width: var(--dimension-6);
  height: var(--dimension-6);
  border-radius: var(--border-radius);
}
</style>
