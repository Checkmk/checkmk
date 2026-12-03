<!--
Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script lang="ts">
import type { AttributeFilter } from 'cmk-shared-typing/typescript/attribute_filter'
import type {
  BinaryConditionChoices,
  BinaryConditionChoicesItem,
  BinaryConditionChoicesValue,
  BooleanChoice,
  CaCertificate,
  CaCertificateChoice,
  CascadingSingleChoice,
  CheckboxListChoice,
  Components,
  ConditionChoices,
  ConditionChoicesValue,
  ConditionGroup,
  DataBackendSettings,
  DcdTelemetryMetricsFilter,
  Dictionary,
  DictionaryElement,
  DictionaryGroup,
  DualListChoice,
  FileUpload,
  FixedValue,
  Float,
  FormSpec,
  Integer,
  Labels,
  LegacyValuespec,
  List,
  ListOfStrings,
  MultilineText,
  MultipleChoiceElement,
  Oauth2ConnectionSetup,
  OptionalChoice,
  Password,
  SingleChoice,
  SingleChoiceElement,
  StaticText,
  TelemetryMetricsCustomQuery,
  TimeSpan,
  TimeSpecific,
  Tuple,
  TwoColumnDictionary,
  ValueSummary
} from 'cmk-shared-typing/typescript/vue_formspec_components'
import type { DualListElement } from 'cmk-ui-library/components/CmkDualList'
import CmkInlineValidation from 'cmk-ui-library/components/user-input/CmkInlineValidation.vue'
import { formatTimeSpan } from 'cmk-ui-library/components/user-input/CmkTimeSpan/timeSpan'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { randomId } from 'cmk-ui-library/lib/randomId'
import { type PropType, type VNode, defineComponent, h } from 'vue'

import type { CheckboxListChoiceElement } from '@/form/private/forms/FormCheckboxListChoice.vue'
import type { FileUploadData } from '@/form/private/forms/FormFileUpload.vue'
import FormLabelsLabel from '@/form/private/forms/FormLabelsLabel.vue'
import {
  type ValidationMessages,
  groupIndexedValidations,
  groupNestedValidations
} from '@/form/private/validation'

import {
  ADDRESS_SEEN_BY_CENTRAL,
  dictionaryOf,
  locatesAFeatureCentrally
} from '@/data-backend/settings'
import { attributeKindPrefix, pillLabel } from '@/telemetry-metrics/attribute-filter/pill-label'
import { fromAttributeFilter } from '@/telemetry-metrics/attributeFilterAdapter'
import {
  compactFunction,
  lookbackLabel,
  typeLabel
} from '@/telemetry-metrics/consolidation/consolidation-label'
import {
  catalogFunctionName,
  consolidationFunctionFromName
} from '@/telemetry-metrics/consolidation/types'
import type {
  ConsolidationFunction,
  ConsolidationParams
} from '@/telemetry-metrics/consolidation/types'
import { clauseSummary, thenStepSummary } from '@/telemetry-metrics/group-by/group-by-label'
import type { GroupByModel } from '@/telemetry-metrics/group-by/types'
import {
  aggregatorToFloatGroupBy,
  aggregatorToThenSteps,
  fractionBelowGroupBy,
  fractionBetweenGroupBy,
  percentileGroupBy
} from '@/telemetry-metrics/group-by/wire'

import {
  type Operator,
  type OperatorI18n,
  translateOperator
} from './private/forms/FormConditionChoices/utils'

const { _t } = usei18n()

function _renderForm(
  formSpec: FormSpec,
  value: unknown,
  backendValidation: ValidationMessages = []
): VNode | null {
  switch ((formSpec as Components).type) {
    case 'dictionary':
      return renderDict(
        formSpec as Dictionary,
        'one_column',
        value as Record<string, unknown>,
        backendValidation
      )
    case 'two_column_dictionary':
      return renderDict(
        formSpec as TwoColumnDictionary,
        'two_columns',
        value as Record<string, unknown>,
        backendValidation
      )
    case 'time_span':
      return renderTimeSpan(formSpec as TimeSpan, value as number)
    case 'string':
    case 'integer':
      return renderIntegerUnit(formSpec as Integer, value as number)
    case 'float':
      return renderFloatUnit(formSpec as Float, value as number)
    case 'metric':
    case 'regex':
    case 'date_picker':
    case 'time_picker':
      return renderSimpleValue(formSpec, value as string, backendValidation)
    case 'single_choice_editable':
    case 'single_choice':
      return renderSingleChoice(formSpec as SingleChoice, value as unknown, backendValidation)
    case 'list':
    case 'list_unique_selection':
      return renderList(formSpec as List, value as unknown[], backendValidation)
    case 'list_of_strings':
      return renderListOfStrings(formSpec as ListOfStrings, value as unknown[], backendValidation)
    case 'cascading_single_choice':
      return renderCascadingSingleChoice(
        formSpec as CascadingSingleChoice,
        value as [string, unknown],
        backendValidation
      )
    case 'condition_choices':
      return renderConditionChoices(formSpec as ConditionChoices, value as ConditionChoicesValue[])
    case 'binary_condition_choices':
      return renderBinaryConditionChoices(
        formSpec as BinaryConditionChoices,
        value as BinaryConditionChoicesValue
      )
    case 'legacy_valuespec':
      return renderLegacyValuespec(formSpec as LegacyValuespec, value, backendValidation)
    case 'fixed_value':
      return renderFixedValue(formSpec as FixedValue)
    case 'static_text':
      return renderStaticText(formSpec as StaticText, value as string)
    case 'boolean_choice':
      return renderBooleanChoice(formSpec as BooleanChoice, value as boolean)
    case 'multiline_text':
    case 'comment_text_area':
      return renderMultilineText(formSpec as MultilineText, value as string)
    case 'ca_certificate':
      return renderCaCertificate(formSpec as CaCertificate, value as string)
    case 'ca_certificate_choice':
      return renderCaCertificateChoice(formSpec as CaCertificateChoice, value as unknown[])
    case 'data_size':
      return renderDataSize(value as [string, string])
    case 'catalog':
      return h('div', 'Catalog does not support readonly')
    case 'dual_list_choice':
      return renderDualListChoice(formSpec as DualListChoice, value as DualListElement[])
    case 'checkbox_list_choice':
      return renderCheckboxListChoice(
        formSpec as CheckboxListChoice,
        value as CheckboxListChoiceElement[]
      )
    case 'password':
      return renderPassword(formSpec as Password, value as (string | boolean)[])
    case 'tuple':
      return renderTuple(formSpec as Tuple, value as unknown[])
    case 'optional_choice':
      return renderOptionalChoice(formSpec as OptionalChoice, value as unknown[])
    case 'simple_password':
      return renderSimplePassword()
    case 'labels':
      return renderLabels(formSpec as Labels, value as Record<string, string>)
    case 'time_specific':
      return renderTimeSpecific(formSpec as TimeSpecific, value, backendValidation)
    case 'file_upload':
      return renderFileUpload(formSpec as FileUpload, value as FileUploadData)
    case 'telemetry_metrics_custom_query':
      return renderTelemetryMetricsCustomQuery(value as TelemetryMetricsCustomQuery)
    case 'dcd_telemetry_metrics_filter':
      return renderDcdTelemetryMetricsFilter(value as DcdTelemetryMetricsFilter)
    case 'oauth2_connection_setup':
      return renderOAuth2ConnectionSetup(formSpec as Oauth2ConnectionSetup, value)
    case 'data_backend_settings':
      return renderDataBackendSettings(
        formSpec as DataBackendSettings,
        value as Record<string, unknown>,
        backendValidation
      )
    // Do not add a default case here. This is intentional to make sure that all form types are covered.
  }
}

// Returns null if there is nothing to show, so callers can omit surrounding decoration
function renderForm(
  formSpec: FormSpec,
  value: unknown,
  backendValidation: ValidationMessages = []
): VNode | null {
  const readOnlyValue = _renderForm(formSpec, value, backendValidation)
  const currentValidation = backendValidation
    .filter(({ location }) => location.length === 0)
    .map(({ message }) => message)
  if (currentValidation.length > 0) {
    return h('div', [h(CmkInlineValidation, { validation: currentValidation }), readOnlyValue])
  }
  return readOnlyValue
}

function renderSimplePassword(): VNode {
  return h('div', ['******'])
}

function renderFileUpload(_formSpec: FileUpload, value: FileUploadData): VNode {
  return h('div', [value.file_name])
}

function renderOAuth2ConnectionSetup(
  formSpec: Oauth2ConnectionSetup,
  value: unknown
): VNode | null {
  return renderForm(formSpec.form_spec, value)
}

function renderDataBackendSettings(
  formSpec: DataBackendSettings,
  value: Record<string, unknown>,
  backendValidation: ValidationMessages
): VNode {
  const showAddress = locatesAFeatureCentrally(formSpec, value)
  return renderDict(
    dictionaryOf(formSpec, (name) => showAddress || name !== ADDRESS_SEEN_BY_CENTRAL),
    'one_column',
    value,
    backendValidation
  )
}

function consolidationParams(
  value: TelemetryMetricsCustomQuery,
  fn: ConsolidationFunction
): ConsolidationParams {
  switch (fn.function) {
    case 'histogram_quantile':
      return { quantile: value.aggregation_histogram_percentile / 100 }
    case 'histogram_fraction_below':
      return { fractionBelowThreshold: value.aggregation_histogram_threshold_for_fraction_below }
    case 'histogram_fraction_between':
      return {
        fractionLowerThreshold: value.aggregation_histogram_lower_threshold_for_fraction_between,
        fractionUpperThreshold: value.aggregation_histogram_upper_threshold_for_fraction_between
      }
    default:
      return {}
  }
}

function preserveGroupByModel(value: TelemetryMetricsCustomQuery): GroupByModel | null {
  switch (value.consolidation_function) {
    case 'histogram_preserve_quantile':
      return percentileGroupBy({
        percentile: value.aggregation_histogram_percentile,
        group_by: value.aggregation_histogram_group_by
      })
    case 'histogram_preserve_fraction_below':
      return fractionBelowGroupBy({
        threshold: value.aggregation_histogram_threshold_for_fraction_below,
        group_by: value.aggregation_histogram_group_by
      })
    case 'histogram_preserve_fraction_between':
      return fractionBetweenGroupBy({
        lower_threshold: value.aggregation_histogram_lower_threshold_for_fraction_between,
        upper_threshold: value.aggregation_histogram_upper_threshold_for_fraction_between,
        group_by: value.aggregation_histogram_group_by
      })
    default:
      return null
  }
}

// OR-of-AND sentence like the editable pills
function attributeFilterSentence(attributeFilter: AttributeFilter | null | undefined): string {
  const attributeGroups = attributeFilter ? fromAttributeFilter(attributeFilter, randomId) : []
  return attributeGroups
    .map((group) =>
      group.conditions.map((condition) => pillLabel(condition)).join(` ${untranslated('AND')} `)
    )
    .join(` ${untranslated('OR')} `)
}

function renderDcdTelemetryMetricsFilter(value: DcdTelemetryMetricsFilter): VNode {
  return h('div', attributeFilterSentence(value.attribute_filter) || _t('All data'))
}

function renderTelemetryMetricsCustomQuery(value: TelemetryMetricsCustomQuery): VNode {
  const rows: VNode[] = []
  const row = (label: string, text: string): VNode =>
    h('tr', [h('td', { class: 'dict_title' }, [label]), h('td', [text])])

  if (value.metric_name) {
    rows.push(row('Metric:', value.metric_name))
  }

  const attributeSentence = attributeFilterSentence(value.attribute_filter)
  if (attributeSentence) {
    rows.push(row('Attributes:', attributeSentence))
  }

  const consolidationFunction = consolidationFunctionFromName(
    catalogFunctionName(value.consolidation_function)
  )
  if (consolidationFunction) {
    rows.push(
      row(
        'Consolidation:',
        `[${typeLabel(consolidationFunction.type)}] ${compactFunction({
          ...consolidationFunction,
          params: consolidationParams(value, consolidationFunction),
          lookbackSeconds: value.aggregation_lookback
        })} · ${lookbackLabel(value.aggregation_lookback)}`
      )
    )
  } else {
    rows.push(row('Aggregation lookback:', lookbackLabel(value.aggregation_lookback)))
    rows.push(row('Percentile (histograms):', `${value.aggregation_histogram_percentile} %`))
  }

  // One row covers both grouping flavours: a preserve function owns the leading clause and
  // every aggregator stage is a then step; otherwise the aggregator's first stage is the clause.
  const preserveGroupBy = preserveGroupByModel(value)
  const groupBy = preserveGroupBy ?? aggregatorToFloatGroupBy(value.aggregator ?? undefined)
  const thenSteps = aggregatorToThenSteps(value.aggregator ?? undefined, groupBy)
  if (preserveGroupBy || value.aggregator) {
    rows.push(
      row('Group by:', [clauseSummary(groupBy), ...thenSteps.map(thenStepSummary)].join(', '))
    )
  } else if (value.aggregation_histogram_group_by.length > 0) {
    rows.push(
      row(
        'Group by:',
        value.aggregation_histogram_group_by
          .map((key) => `${attributeKindPrefix(key.kind)}${key.key}`)
          .join(', ')
      )
    )
  }

  rows.push(row('Service name template:', value.service_name_template))

  return h(
    'table',
    { class: 'form-readonly__dictionary form-readonly__telemetry-metrics-query' },
    rows
  )
}

function renderOptionalChoice(
  formSpec: OptionalChoice,
  value: unknown,
  backendValidation: ValidationMessages = []
): VNode {
  if (value === null) {
    return h('div', h('i', formSpec.i18n.none_label))
  }
  const embeddedMessages: ValidationMessages = []
  const localMessages: ValidationMessages = []
  backendValidation.forEach((msg) => {
    if (msg['location'].length > 0) {
      embeddedMessages.push({
        location: msg.location.slice(1),
        message: msg.message,
        replacement_value: msg.replacement_value
      })
    } else {
      localMessages.push(msg)
    }
  })

  const errorFields: VNode[] = []
  localMessages.forEach((msg) => {
    errorFields.push(h('label', [msg.message]))
  })

  const embeddedResult = renderForm(formSpec.parameter_form, value, embeddedMessages)
  return h('div', [errorFields.concat(embeddedResult ? [embeddedResult] : [])])
}

function renderTuple(
  formSpec: Tuple,
  value: unknown[],
  backendValidation: ValidationMessages = []
): VNode {
  const [tupleValidations, elementValidations] = groupIndexedValidations(
    backendValidation,
    value.length
  )

  return h('div', { class: `form-readonly__tuple form-readonly__tuple__layout-horizontal` }, [
    ...tupleValidations.map((validation: string) => {
      return h('label', [validation])
    }),
    ...formSpec.elements.map((element, index) => {
      return h('span', [
        renderForm(element, value[index], elementValidations[index]),
        index !== formSpec.elements.length - 1 ? ', ' : ''
      ])
    })
  ])
}

function renderDualListChoice(formSpec: DualListChoice, value: DualListElement[]): VNode {
  let localElements: MultipleChoiceElement[] = formSpec.elements
  if (formSpec.autocompleter) {
    localElements = [...localElements, ...value]
  }
  return renderMultipleChoice(
    formSpec,
    localElements,
    value.map((element) => element.name)
  )
}

interface LabelledRow {
  label: string | null
  content: string | VNode
}

function renderLabelledRows(rows: LabelledRow[]): VNode {
  return h(
    'table',
    { class: 'form-readonly__labelled-rows' },
    rows.map((row) =>
      h(
        'tr',
        row.label === null
          ? [h('td', [row.content])]
          : [h('td', `${row.label}:`), h('td', [row.content])]
      )
    )
  )
}

function describes(summary: ValueSummary | undefined, value: unknown): boolean {
  return summary !== undefined && JSON.stringify(summary.value) === JSON.stringify(value)
}

function summariesOf(summaries: ValueSummary[], values: unknown[]): ValueSummary[] | null {
  const matched = values.map((value, index) =>
    describes(summaries[index], value)
      ? summaries[index]
      : summaries.find((summary) => describes(summary, value))
  )
  return matched.every((summary) => summary !== undefined) ? matched : null
}

function renderValueSummaries(summaries: ValueSummary[]): VNode {
  return renderLabelledRows(
    summaries.map((summary) => ({
      label: summary.label,
      content: h(
        'div',
        { class: 'form-readonly__detail-groups' },
        summary.detail_groups.map((details) =>
          renderLabelledRows(
            details.map((detail) => ({ label: detail.title, content: detail.text }))
          )
        )
      )
    }))
  )
}

function renderCheckboxListChoice(
  formSpec: CheckboxListChoice,
  value: CheckboxListChoiceElement[]
): VNode {
  return renderMultipleChoice(
    formSpec,
    formSpec.elements,
    value.map((element) => element.name)
  )
}

function renderMultipleChoice(
  formSpec: DualListChoice | CheckboxListChoice,
  elements: MultipleChoiceElement[],
  value: string[]
): VNode {
  if (value.length === 0) {
    return h('div', { class: 'form-readonly__multiple-choice' }, [formSpec.no_element_label])
  }
  const nameToTitle: Record<string, string> = {}
  for (const element of elements) {
    nameToTitle[element.name] = element.title
  }

  const maxEntries = 5
  const textSpans: VNode[] = []

  // WIP: no i18n...
  for (const [index, entry] of value.entries()) {
    if (index >= maxEntries) {
      break
    }
    textSpans.push(h('span', nameToTitle[entry]!))
  }
  if (value.length > maxEntries) {
    const moreText = formSpec.i18n.and_x_more.replace('%(count)s', `${value.length - maxEntries}`)
    textSpans.push(
      h('span', { class: 'form-readonly__multiple-choice__max-entries' }, ` ${moreText}`)
    )
  }
  return h('div', { class: 'form-readonly__multiple-choice' }, textSpans)
}

function renderDataSize(value: [string, string]): VNode {
  return h('div', [h('span', value[0]), h('span', ' '), h('span', value[1])])
}

function renderTextLines(label: string | null, value: string, monospaced: boolean): VNode {
  const lines: VNode[] = []
  if (label) {
    lines.push(h('span', label))
    lines.push(h('br'))
  }

  value.split('\n').forEach((line) => {
    lines.push(h('span', { style: 'white-space: pre-wrap' }, line))
    lines.push(h('br'))
  })

  const style = monospaced ? 'font-family: monospace, sans-serif' : ''
  return h('div', { style: style }, lines)
}

function renderMultilineText(formSpec: MultilineText, value: string): VNode {
  return renderTextLines(formSpec.label, value, formSpec.monospaced)
}

function renderCaCertificate(formSpec: CaCertificate, value: string): VNode {
  // PEM text is always monospaced, the form spec has no flag to opt out of it.
  return renderTextLines(formSpec.label, value, true)
}

function renderCaCertificateChoice(formSpec: CaCertificateChoice, value: unknown[]): VNode {
  return renderValueSummaries(
    formSpec.elements.map((element) => ({
      ...element,
      label: value.includes(element.value) ? formSpec.chosen_label : formSpec.not_chosen_label
    }))
  )
}

function renderBooleanChoice(formSpec: BooleanChoice, value: boolean): VNode {
  return h('div', [
    `${formSpec.label}${formSpec.label ? ': ' : ''}${value ? formSpec.text_on : formSpec.text_off}`
  ])
}

function renderFixedValue(formSpec: FixedValue): VNode | null {
  const shownValue = formSpec.label ?? formSpec.value
  if (shownValue === null || shownValue === '') {
    return null
  }
  return h('div', shownValue as string)
}

function renderStaticText(formSpec: StaticText, value: string): VNode {
  const text = typeof value === 'string' ? value : ''
  if (formSpec.style === 'preformatted') {
    return h('pre', { class: 'vs_fixed_value' }, text)
  }
  return h('div', text)
}

function renderIntegerUnit(formSpec: Integer, value: number): VNode {
  let shownValue = `${value}`
  if (formSpec.unit) {
    shownValue += ` ${formSpec.unit}`
  }
  return h('span', shownValue)
}
function renderFloatUnit(formSpec: Float, value: number): VNode {
  let shownValue = `${value}`
  if (formSpec.unit) {
    shownValue += ` ${formSpec.unit}`
  }
  return h('span', shownValue)
}

function renderDict(
  formSpec: Dictionary | TwoColumnDictionary,
  layout: 'one_column' | 'two_columns',
  value: Record<string, unknown>,
  backendValidation: ValidationMessages
): VNode {
  const dictElements: VNode[] = []
  // Note: Dictionary validations are not shown
  const [, elementValidations] = groupNestedValidations(formSpec.elements, backendValidation)

  const DICT_ELEMENT_NO_GROUP = '-ungrouped-'
  const groups: Record<string, DictionaryElement[]> = {}
  groups[DICT_ELEMENT_NO_GROUP] = []
  const groupByKey: Record<string, DictionaryGroup> = {}
  groupByKey[DICT_ELEMENT_NO_GROUP] = {
    key: DICT_ELEMENT_NO_GROUP,
    title: '',
    help: null,
    layout: 'vertical'
  }

  formSpec.elements.forEach((element) => {
    if (element.group === null) {
      groups[DICT_ELEMENT_NO_GROUP]!.push(element)
    } else {
      if (!groups[element.group.key!]) {
        groups[element.group.key!] = []
        groupByKey[element.group.key!] = element.group!
      }
      groups[element.group.key!]!.push(element)
    }
  })

  for (const [groupKey, groupElements] of Object.entries(groups)) {
    const elements: [string, VNode | null][] = []
    groupElements.forEach((element) => {
      if (value[element.name] === undefined) {
        return
      }

      // The row is kept even without a rendered value, since the presence of the key is information
      const elementForm = renderForm(
        element.parameter_form,
        value[element.name],
        elementValidations[element.name] || []
      )
      elements.push([element.parameter_form.title, elementForm])
    })
    const group = groupByKey[groupKey]!
    if (groupKey === DICT_ELEMENT_NO_GROUP) {
      elements.forEach((element) => {
        dictElements.push(
          h('tr', [
            h('td', { class: 'dict_title' }, [element[0] ? `${element[0]}:` : '']),
            h('td', { class: 'dict_value' }, [element[1]])
          ])
        )
      })
    } else {
      const subTableRows: VNode[] = []
      elements.forEach((element) => {
        subTableRows.push(
          h('tr', [
            h('td', { class: 'dict_title' }, [element[0] ? `${element[0]}:` : '']),
            h('td', { class: 'dict_value' }, [element[1]])
          ])
        )
      })

      const subTable = h(
        'table',
        {
          class: 'form-readonly__group-table'
        },
        subTableRows
      )

      dictElements.push(
        h('tr', { class: 'dict_group' }, [
          h('td', { class: 'dict_group_title' }, [group.title ? `${group.title}:` : '']),
          h('td', { class: 'dict_value' }, [subTable])
        ])
      )
    }
  }

  const cssClasses = [
    'form-readonly__dictionary',
    layout === 'two_columns' ? 'form-readonly__dictionary--two_columns' : ''
  ]

  if (dictElements.length === 0) {
    dictElements.push(
      h('tr', [
        h('td', { class: 'dict_title' }, [formSpec.no_elements_text]),
        h('td', { class: 'dict_value' }, [])
      ])
    )
  }
  return h('table', { class: cssClasses }, dictElements)
}

function computeUsedValue(
  value: unknown,
  backendValidation: ValidationMessages = []
): [string, boolean, string] {
  if (backendValidation.length > 0) {
    return [backendValidation[0]!.replacement_value as string, true, backendValidation[0]!.message]
  }
  return [value as string, false, '']
}

function renderSimpleValue(
  _formSpec: FormSpec,
  value: string,
  backendValidation: ValidationMessages = []
): VNode {
  const [usedValue, isError, errorMessage] = computeUsedValue(value, backendValidation)
  const cssClasses = ['form-readonly__simple-value', isError ? 'form-readonly__error' : '']
  return h('div', { class: cssClasses }, isError ? [`${usedValue} - ${errorMessage}`] : [usedValue])
}

function renderPassword(formSpec: Password, value: (string | boolean)[]): VNode {
  if (value[0] === 'explicit_password') {
    return h('div', [`${formSpec.i18n.explicit_password}: ******`])
  }

  const storeChoice = formSpec.password_store_choices.find(
    (choice) => choice.password_id === value[1]
  )
  if (storeChoice) {
    return h('div', [`${formSpec.i18n.password_store}: ${storeChoice.name}`])
  } else {
    return h('div', [`${formSpec.i18n.password_store}: ${formSpec.i18n.password_choice_invalid}`])
  }
}

function renderTimeSpan(formSpec: TimeSpan, value: number): VNode {
  return h('div', [formatTimeSpan(value, formSpec.displayed_magnitudes, formSpec.i18n)])
}

function renderSingleChoice(
  formSpec: { elements: SingleChoiceElement[] },
  value: unknown,
  backendValidation: ValidationMessages = []
): VNode {
  for (const element of formSpec.elements) {
    if (element.name === value) {
      return h('div', [element.title])
    }
  }

  // Value not found in valid values. Try to show error
  const [usedValue, isError, errorMessage] = computeUsedValue(value, backendValidation)
  if (isError) {
    return h('div', { class: 'form-readonly__error' }, [`${usedValue} - ${errorMessage}`])
  }

  // In case no validation message is present, we still want to show raw_value
  // (This should not happen in production, but is useful for debugging)
  return h('div', { class: 'form-readonly__error' }, [`${usedValue} - Invalid value`])
}

function renderList(
  formSpec: List,
  value: unknown[],
  backendValidation: ValidationMessages
): VNode {
  const [listValidations, elementValidations] = groupIndexedValidations(
    backendValidation,
    value.length
  )
  if (value.length === 0) {
    return h('div', [formSpec.no_element_label])
  }
  const summaries =
    formSpec.element_summaries && backendValidation.length === 0
      ? summariesOf(formSpec.element_summaries, value)
      : null
  if (summaries !== null) {
    return renderValueSummaries(summaries)
  }
  const listResults = []
  listValidations.forEach((validation: string) => {
    listResults.push(h('label', [validation]))
  })

  for (let i = 0; i < value.length; i++) {
    listResults.push(
      h('li', [
        renderForm(
          formSpec.element_template,
          value[i],
          elementValidations[i] ? elementValidations[i] : []
        )
      ])
    )
  }
  return h('ul', { class: 'form-readonly__list' }, listResults)
}

function renderListOfStrings(
  formSpec: ListOfStrings,
  value: unknown[],
  backendValidation: ValidationMessages
): VNode {
  const [listValidations, elementValidations] = groupIndexedValidations(
    backendValidation,
    value.length
  )
  if (value.length === 0) {
    return h('div', ['[]'])
  }
  const listResults = []

  if (listValidations.length > 0) {
    listResults.push(
      h(
        'li',
        listValidations.map((validation: string) => h('label', [validation]))
      )
    )
  }

  const formContent = []
  for (let i = 0; i < value.length; i++) {
    const rendered = renderForm(
      formSpec.string_spec,
      value[i],
      elementValidations[i] ? elementValidations[i] : []
    )
    formContent.push(rendered)
    if (i < value.length - 1 && value[i + 1]) {
      formContent.push(', ')
    }
  }

  listResults.push(h('li', h('span', formContent)))

  return h('ul', { class: 'form-readonly__list' }, listResults)
}

function renderCascadingSingleChoice(
  formSpec: CascadingSingleChoice,
  value: [string, unknown],
  backendValidation: ValidationMessages
): VNode {
  for (const element of formSpec.elements) {
    if (element.name === value[0]) {
      const rendered = renderForm(element.parameter_form, value[1], backendValidation)
      return h(
        'div',
        h('div', { class: 'form-readonly__cascading-single-choice__layout-horizontal' }, [
          // notification explicitly defines empty string title:
          h(
            'div',
            { style: 'vertical-align: top;' },
            rendered ? element.title.concat(':') : element.title
          ),
          ...(rendered ? [h('div', [rendered])] : [])
        ])
      )
    }
  }
  return h([])
}

function renderTimeSpecific(
  formSpec: TimeSpecific,
  value: unknown,
  backendValidation: ValidationMessages
): VNode {
  const isActive = typeof value === 'object' && value !== null && 'tp_default_value' in value
  if (isActive) {
    return h('div', [renderForm(formSpec.parameter_form_enabled, value, backendValidation)])
  } else {
    return h('div', [renderForm(formSpec.parameter_form_disabled, value, backendValidation)])
  }
}

interface PreRenderedHtml {
  input_html: string
  readonly_html: string
}

function renderLegacyValuespec(
  _formSpec: LegacyValuespec,
  value: unknown,
  backendValidation: ValidationMessages
): VNode {
  return h('div', [
    h('div', {
      class: 'legacy_valuespec',
      innerHTML: (value as PreRenderedHtml).readonly_html
    }),
    h('div', { validation: backendValidation })
  ])
}

function renderConditionChoiceGroup(
  group: ConditionGroup,
  value: ConditionChoicesValue,
  i18n: OperatorI18n
): VNode {
  const condition = Object.values(value.value)[0] as string | string[]
  const conditionList = condition instanceof Array ? condition : [condition]
  const operator = translateOperator(i18n, Object.keys(value.value)[0] as Operator)
  return h('tr', [
    h('td', group.title.concat(':')),
    h('td', [
      h('table', { class: 'force-inline-th' }, [
        h('tbody', [
          h('th', h('b', { class: 'font-weight-normal' }, operator)),
          ...conditionList.map((cValue) =>
            h('tr', h('td', group.conditions.find((cGroup) => cGroup.name === cValue)?.title))
          )
        ])
      ])
    ])
  ])
}

function renderConditionChoices(formSpec: ConditionChoices, value: ConditionChoicesValue[]): VNode {
  return h('table', { class: 'form-readonly__table' }, [
    h('tbody', [
      value.map((v) => {
        const group = formSpec.condition_groups[v.group_name]
        if (group === undefined) {
          throw new Error('Invalid group')
        }
        return renderConditionChoiceGroup(group, v, formSpec.i18n)
      })
    ])
  ])
}

function renderBinaryConditionChoicesGroup(items: BinaryConditionChoicesItem[]): VNode {
  // TODO use translated texts
  const parts = []
  for (const [index, item] of items.entries()) {
    if (index === 0) {
      if (item.operator === 'not') {
        parts.push('not')
      }
    } else {
      if (item.operator === 'not') {
        parts.push('and not')
      } else {
        parts.push(item.operator)
      }
    }
    parts.push(item.label)
  }
  return h('td', `[ ${parts.join(' ')} ]`)
}

function renderBinaryConditionChoices(
  formSpec: BinaryConditionChoices,
  value: BinaryConditionChoicesValue
): VNode {
  // TODO use translated texts
  return h('table', { class: 'form-readonly__table' }, [
    h('tbody', [
      value.map((v, index) => {
        if (index === 0) {
          return h('tr', [
            h('td', `${formSpec.label}:`),
            renderBinaryConditionChoicesGroup(v.label_group)
          ])
        } else {
          return h('tr', [
            h('td', `{v.operator}:`),
            renderBinaryConditionChoicesGroup(v.label_group)
          ])
        }
      })
    ])
  ])
}

function renderLabels(formSpec: Labels, value: Record<string, string>): VNode {
  return h(
    'div',
    { class: 'form-readonly__labels' },
    Object.entries(value).map(([key, value]) => {
      return h(FormLabelsLabel, {
        labelSource: formSpec.label_source,
        value: `${key}: ${value}`
      })
    })
  )
}

export default defineComponent({
  props: {
    spec: { type: Object as PropType<FormSpec>, required: true },
    data: { type: null as unknown as PropType<unknown>, required: true },
    backendValidation: { type: Object as PropType<ValidationMessages>, required: true }
  },
  render() {
    const form = renderForm(this.spec, this.data, this.backendValidation)
    if (this.backendValidation.length > 0) {
      return h('div', [
        h(CmkInlineValidation, { validation: [_t('The value of this rule is not valid.')] }),
        form
      ])
    }
    return form
  }
})
</script>

<style scoped>
/* stylelint-disable no-descending-specificity */

.form-readonly__error {
  background-color: var(--form-readonly-error-bg-color);
}

table.form-readonly__table {
  margin-top: 0;
  border-collapse: collapse;

  td {
    vertical-align: top;
    padding: 0 5px 0 0;
  }

  table {
    border-collapse: collapse;

    /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
    &.force-inline-th > tbody {
      & > tr {
        display: inline-block;
        margin-top: -1px;

        & > td {
          display: inline-block !important;
          vertical-align: top;
          padding: 0 5px 0 0;
        }
      }

      & > th {
        display: inline-block;
        padding-right: 5px;
      }
    }
  }

  /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
  .font-weight-normal {
    font-weight: normal;
  }
}

.form-readonly__simple-value {
  display: inline-block;
}

.form-readonly__dictionary {
  display: inline-table;
  border-spacing: 0;

  > tr {
    /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
    > td.dict_title {
      min-width: 17ch;
      max-width: 70ch;
      white-space: normal;
      overflow-wrap: break-word;
    }
  }

  > tr > td,
  > tr > th {
    vertical-align: top;
    padding-top: 0;
    padding-bottom: var(--spacing-half);
    padding-right: 4px;
  }

  /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
  .form-readonly__group-table {
    margin-top: 0;
    border-collapse: collapse;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--spacing-half);

    td {
      height: auto;
      vertical-align: top;
      padding-top: 0;
    }
    /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
    .dict_title {
      padding-right: 8px;
      white-space: nowrap;
    }
    /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
    .dict_value {
      padding-right: 8px;
    }

    tr {
      display: flex;
      flex-direction: row;
      vertical-align: top;
    }
  }
}

/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.form-readonly__dictionary--two_columns > tr {
  line-height: 18px;

  > th {
    width: 130px;
    padding-right: 16px;
    font-weight: var(--font-weight-bold);
    vertical-align: top;
    padding-top: 0;
  }

  > td > .form-readonly__multiple-choice span {
    display: block;

    &::before {
      content: '';
    }
  }
}

.form-readonly__multiple-choice span {
  &:not(:first-child)::before {
    content: ', ';
  }

  /* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
  &.form-readonly__multiple-choice__max-entries::before {
    content: '';
  }
}

.form-readonly__labelled-rows td {
  vertical-align: top;
  overflow-wrap: anywhere;

  &:first-child:not(:last-child) {
    padding-right: 8px;
    white-space: nowrap;
  }
}

.form-readonly__detail-groups {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
}

.form-readonly__list {
  padding-left: 0 !important;
  margin: 0;
  list-style-position: inside;
  list-style-type: circle;

  > li {
    display: flex;
    padding-left: 0 !important;
    margin-left: 0 !important;
  }
}

.form-readonly__list > li > div {
  display: inline-block;
}

.form-readonly__telemetry-metrics-query {
  padding: var(--spacing);
  border: 1px solid var(--default-border-color);
  border-radius: var(--border-radius);
}

.form-readonly__list > li:not(:first-child) > .form-readonly__telemetry-metrics-query {
  margin-top: var(--spacing);
}

.form-readonly__labels {
  display: flex;
  flex-flow: row wrap;
  justify-content: start;
  align-items: center;
  gap: 5px 0;
}

/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.form-readonly__cascading-single-choice__layout-horizontal {
  margin-bottom: 4px;
}

/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.form-readonly__cascading-single-choice__layout-horizontal > div {
  margin-right: var(--spacing-half);
  display: inline-block;
}

.form-readonly__tuple > span > * {
  display: inline;
}

/* stylelint-disable-next-line checkmk/vue-bem-naming-convention */
.form-readonly__tuple__layout-horizontal > span {
  margin: 0;
}
</style>
