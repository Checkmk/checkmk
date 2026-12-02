/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type {
  BinaryConditionChoicesValue,
  ConditionChoices,
  ConditionChoicesValue,
  Dictionary,
  FormSpec,
  SingleChoice
} from 'cmk-shared-typing/typescript/vue_formspec_components'
import usei18n from 'cmk-ui-library/lib/i18n'

import type { SummaryLine } from '@/mode-custom-services/querySummary'

import type { FolderPaths, HostConditions } from './types'

// Up to this many tags, labels or hosts are listed, more are only counted.
const LISTED_LIMIT = 2

function isDictionary(spec: FormSpec): spec is Dictionary {
  return (spec as { type?: string }).type === 'dictionary'
}

function elementSpec<Spec extends FormSpec>(
  spec: FormSpec,
  name: string,
  type: string
): Spec | null {
  if (!isDictionary(spec)) {
    return null
  }
  const form = spec.elements.find((element) => element.name === name)?.parameter_form
  return form !== undefined && (form as { type?: string }).type === type ? (form as Spec) : null
}

// The folder choice indents each subfolder title like a tree: "      └─ Linux"
const TREE_PREFIX = /^[\s\u00a0]*\u2514\u2500\s*/

/** Only the name of the folder, not its place in the tree */
function folderName(conditions: HostConditions, spec: FormSpec, folderPaths: FolderPaths): string {
  const choice = elementSpec<SingleChoice>(spec, 'folder_path', 'single_choice')
  const title = choice?.elements.find((element) => element.name === conditions.folder_path)?.title
  if (title !== undefined) {
    return title.replace(TREE_PREFIX, '')
  }
  const { _t } = usei18n()
  return folderPaths[conditions.folder_path]?.split('/').at(-1) || _t('Main')
}

function tagText(condition: ConditionChoicesValue, spec: ConditionChoices | null): string {
  const { _t } = usei18n()
  const group = spec?.condition_groups[condition.group_name]
  const groupTitle = group?.title ?? condition.group_name
  const tag = (name: string) => group?.conditions.find((c) => c.name === name)?.title ?? name
  const { value } = condition
  if ('oper_eq' in value) {
    return _t('%{group} is %{tag}', { group: groupTitle, tag: tag(value.oper_eq) })
  }
  if ('oper_ne' in value) {
    return _t('%{group} is not %{tag}', { group: groupTitle, tag: tag(value.oper_ne) })
  }
  if ('oper_or' in value) {
    const tags = value.oper_or.map(tag).join(', ')
    return _t('%{group} is one of %{tags}', { group: groupTitle, tags })
  }
  const tags = value.oper_nor.map(tag).join(', ')
  return _t('%{group} is none of %{tags}', { group: groupTitle, tags })
}

function labelsText(groups: BinaryConditionChoicesValue): string {
  const { _t } = usei18n()
  const joins = { and: _t('and'), or: _t('or'), not: _t('and not') }
  const parts: string[] = []
  groups.forEach((group, groupIndex) => {
    group.label_group.forEach((item, itemIndex) => {
      // The first label of a group joins the labels before it the way its group does.
      if (itemIndex > 0) {
        parts.push(joins[item.operator])
      } else if (groupIndex > 0) {
        parts.push(joins[group.operator])
      } else if (group.operator === 'not') {
        parts.push(_t('not'))
      }
      if (itemIndex === 0 && item.operator === 'not') {
        parts.push(_t('not'))
      }
      parts.push(item.label)
    })
  })
  return parts.join(' ')
}

/** The host conditions of an alert, one line each, counting what is too long to list */
export function conditionsSummary(
  conditions: HostConditions,
  spec: FormSpec,
  folderPaths: FolderPaths
): SummaryLine[] {
  const { _t, _tn } = usei18n()
  const lines: SummaryLine[] = [
    { label: _t('Folder'), value: folderName(conditions, spec, folderPaths) }
  ]

  const tags = conditions.host_tags ?? []
  if (tags.length > 0) {
    const tagSpec = elementSpec<ConditionChoices>(spec, 'host_tags', 'condition_choices')
    lines.push({
      label: _t('Host tags'),
      value:
        tags.length > LISTED_LIMIT
          ? _tn('%{n} condition', '%{n} conditions', tags.length, { n: tags.length })
          : tags.map((tag) => tagText(tag, tagSpec)).join(', ')
    })
  }

  const labelGroups = (conditions.host_label_groups ?? []).filter(
    (group) => group.label_group.length > 0
  )
  const labelCount = labelGroups.reduce((count, group) => count + group.label_group.length, 0)
  if (labelCount > 0) {
    lines.push({
      label: _t('Host labels'),
      value:
        labelCount > LISTED_LIMIT
          ? _tn('%{n} label', '%{n} labels', labelCount, { n: labelCount })
          : labelsText(labelGroups)
    })
  }

  const explicitHosts = conditions.explicit_hosts
  const hosts = (explicitHosts?.value ?? []).filter((host) => host !== '')
  if (explicitHosts && hosts.length > 0) {
    const listed =
      hosts.length > LISTED_LIMIT
        ? _tn('%{n} host', '%{n} hosts', hosts.length, { n: hosts.length })
        : hosts.join(', ')
    lines.push({
      label: _t('Explicit hosts'),
      value: explicitHosts.negate ? _t('All except %{hosts}', { hosts: listed }) : listed
    })
  }
  return lines
}
