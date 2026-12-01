/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Colors } from 'cmk-ui-library/components/CmkTag.vue'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'

import type { FieldConditionMap, LabelValue } from '@/monitoring/shared/api/types'
import {
  type LabelCellItem,
  type TagItem,
  isTagItem,
  labelItemText
} from '@/monitoring/shared/components/cell/labelCellItem'

const SOURCE_COLORS: Record<string, Colors> = {
  discovered: 'discovered',
  explicit: 'explicit',
  ruleset: 'ruleset'
}

/**
 * The colour of the source a label was set from, and the cyan the classic view gives one whose
 * source says nothing. A service label is the usual one to arrive that way.
 */
export function labelColor(source: string): Colors {
  return SOURCE_COLORS[source] ?? 'label'
}

/** Order entries alphabetically, so a row reads the same on every refresh. */
function sortedByText<Item extends LabelCellItem>(items: Item[]): Item[] {
  return items.sort((first, second) => labelItemText(first).localeCompare(labelItemText(second)))
}

/**
 * Render labels as `key: value` entries, colored by the source they were set from and ordered
 * alphabetically so a row reads the same on every refresh.
 */
export function toLabelItems(labels: Record<string, LabelValue>): LabelCellItem[] {
  return sortedByText(
    Object.entries(labels).map(([key, label]) => ({
      keyValue: { key, value: label.value },
      color: labelColor(label.source)
    }))
  )
}

/** Render plain names, e.g. contacts and contact groups, as entries. */
export function toNameItems(names: string[]): LabelCellItem[] {
  return sortedByText(names.map((name) => ({ text: name as TranslatedString })))
}

/** Render tags as `group: value` entries, in the plain grey they share with a contact group. */
export function toTagItems(tags: Record<string, string>): TagItem[] {
  return sortedByText(
    Object.entries(tags).map(([group, value]) => ({
      text: `${group}: ${value}` as TranslatedString,
      tag: { group, value }
    }))
  )
}

/** Narrow the listing to what is in the group an entry names. */
export function groupCondition(item: LabelCellItem): FieldConditionMap['groups'] {
  return { type: 'condition', field: 'groups', op: 'one_of', value: [labelItemText(item)] }
}

export function tagCondition(item: LabelCellItem): FieldConditionMap['tags'] {
  if (!isTagItem(item)) {
    throw new Error(`Not a tag entry: ${labelItemText(item)}`)
  }
  return {
    type: 'condition',
    field: 'tags',
    op: 'all_of',
    value: [`${item.tag.group}:${item.tag.value}`]
  }
}

export function contactCondition(item: LabelCellItem): FieldConditionMap['contacts'] {
  return { type: 'condition', field: 'contacts', op: 'one_of', value: [labelItemText(item)] }
}

export function contactGroupCondition(item: LabelCellItem): FieldConditionMap['contact_groups'] {
  return {
    type: 'condition',
    field: 'contact_groups',
    op: 'one_of',
    value: [labelItemText(item)]
  }
}

/** A trailing `*` is a prefix match in the label filter, a backslash makes it a literal `*`. */
function exactLabelValue(value: string): string {
  return value.endsWith('*') ? `${value.slice(0, -1)}\\*` : value
}

/** Narrow the listing to what carries the label an entry shows, with exactly that value. */
export function labelCondition(item: LabelCellItem): FieldConditionMap['labels'] {
  const pair =
    'keyValue' in item ? `${item.keyValue.key}:${exactLabelValue(item.keyValue.value)}` : item.text
  return { type: 'condition', field: 'labels', op: 'all_of', value: [pair] }
}
