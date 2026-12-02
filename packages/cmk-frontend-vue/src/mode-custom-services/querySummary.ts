/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Aggregator } from 'cmk-shared-typing/typescript/aggregation'
import type { AttributeFilter } from 'cmk-shared-typing/typescript/attribute_filter'
import type { ConsolidationFunction as WireConsolidationFunction } from 'cmk-shared-typing/typescript/consolidation'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { randomId } from 'cmk-ui-library/lib/randomId'

import { consolidationModelFromWire } from '@/telemetry-metrics-custom-query/consolidation'
import { pillLabel } from '@/telemetry-metrics/attribute-filter/pill-label'
import { fromAttributeFilter } from '@/telemetry-metrics/attributeFilterAdapter'
import {
  compactFunction,
  lookbackLabel,
  typeLabel
} from '@/telemetry-metrics/consolidation/consolidation-label'
import { clauseSummary, thenStepSummary } from '@/telemetry-metrics/group-by/group-by-label'
import type { GroupByModel } from '@/telemetry-metrics/group-by/types'
import {
  aggregatorToFloatGroupBy,
  aggregatorToThenSteps,
  fractionBelowGroupBy,
  fractionBetweenGroupBy,
  percentileGroupBy
} from '@/telemetry-metrics/group-by/wire'

import type { ServiceModel } from './types'

export interface SummaryLine {
  label: TranslatedString
  value: string
}

function attributesText(filter: AttributeFilter): string {
  return fromAttributeFilter(filter, randomId)
    .map((group) => group.conditions.map(pillLabel).join(` ${untranslated('AND')} `))
    .join(` ${untranslated('OR')} `)
}

// The preserve functions hold their percentile or thresholds in the consolidation, which
// only names them "preserve histograms".
function preserveGroupBy(consolidation: WireConsolidationFunction): GroupByModel | null {
  switch (consolidation.function) {
    case 'histogram_preserve_quantile':
      return percentileGroupBy(consolidation)
    case 'histogram_preserve_fraction_below':
      return fractionBelowGroupBy(consolidation)
    case 'histogram_preserve_fraction_between':
      return fractionBetweenGroupBy(consolidation)
    default:
      return null
  }
}

function groupingText(
  consolidation: WireConsolidationFunction,
  aggregator: Aggregator | undefined
): string | null {
  const preserve = preserveGroupBy(consolidation)
  if (preserve === null && aggregator === undefined) {
    return null
  }
  const groupBy = preserve ?? aggregatorToFloatGroupBy(aggregator)
  return [
    clauseSummary(groupBy),
    ...aggregatorToThenSteps(aggregator, groupBy).map(thenStepSummary)
  ].join(', ')
}

export function querySummary(model: ServiceModel): SummaryLine[] {
  const { _t } = usei18n()
  const consolidation = consolidationModelFromWire(model.consolidation)
  const lines: SummaryLine[] = [
    { label: _t('Metric'), value: model.metricName ?? '' },
    {
      label: _t('Consolidation'),
      value: `${typeLabel(consolidation.type)}: ${compactFunction(consolidation)} ${lookbackLabel(consolidation.lookbackSeconds)}`
    }
  ]
  // An empty AND matches every series
  const filterText =
    model.attributeFilter === undefined ? '' : attributesText(model.attributeFilter)
  if (filterText !== '') {
    lines.splice(1, 0, { label: _t('Attributes'), value: filterText })
  }
  const grouping = groupingText(model.consolidation, model.aggregator)
  if (grouping !== null) {
    lines.push({ label: _t('Grouping'), value: grouping })
  }
  return lines
}
