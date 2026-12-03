<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Content component for the "string-input-with-checkbox-list" filter type: a free-text input on
`field`, a checkbox list on `checkboxField`, and optional boolean `flags` below them, e.g. the
host column of All services with the host's name, its state and whether it is in downtime. Each
part edits its own slice of the one column node; a slice spanning several conditions is
AND-combined into it.
-->
<script
  setup
  lang="ts"
  generic="F extends FilterField, CF extends FilterField, BF extends FilterField"
>
import { computed } from 'vue'

import type { ColumnFilterNode, FilterField, FilterNode } from '@/monitoring/shared/api/types'
import {
  getColumnNodes,
  getTopLevelConditions,
  setColumnNodes,
  setCondition
} from '@/monitoring/shared/services/filterNodeUtils'

import FilterBooleanGroup from './FilterBooleanGroup.vue'
import FilterCheckboxList from './FilterCheckboxList.vue'
import FilterStringInput from './FilterStringInput.vue'
import type {
  BooleanGroupFilter,
  CheckboxListFilter,
  StringInputFilter,
  StringInputWithCheckboxListFilter
} from './types'

const props = defineProps<{ definition: StringInputWithCheckboxListFilter<F, CF, BF> }>()

const model = defineModel<ColumnFilterNode<F | CF | BF> | undefined>({ default: undefined })

const flagFields = computed<BF[]>(() => (props.definition.flags ?? []).map((flag) => flag.field))

function withFlags(
  node: ColumnFilterNode<F | CF | BF> | undefined,
  flags: ColumnFilterNode<BF> | undefined
): ColumnFilterNode<F | CF | BF> | undefined {
  return setColumnNodes(
    node as FilterNode | undefined,
    flagFields.value,
    flags as FilterNode | undefined
  ) as ColumnFilterNode<F | CF | BF> | undefined
}

function withCheckbox(
  node: ColumnFilterNode<F | CF | BF> | undefined,
  checkbox: ColumnFilterNode<CF> | undefined
): ColumnFilterNode<F | CF | BF> | undefined {
  return setCondition(
    node as FilterNode | undefined,
    props.definition.checkboxField,
    checkbox as FilterNode | undefined
  ) as ColumnFilterNode<F | CF | BF> | undefined
}

const stringInputDefinition = computed<StringInputFilter<F>>(() => ({
  type: 'string-input',
  field: props.definition.field
}))

const stringInputModel = computed<ColumnFilterNode<F> | undefined>({
  get: () =>
    withFlags(withCheckbox(model.value, undefined), undefined) as ColumnFilterNode<F> | undefined,
  set: (value) => {
    model.value = withFlags(
      withCheckbox(value as ColumnFilterNode<F | CF | BF> | undefined, checkboxModel.value),
      flagsModel.value
    )
  }
})

const checkboxDefinition = computed<CheckboxListFilter<CF>>(() => ({
  type: 'checkbox-list',
  field: props.definition.checkboxField,
  options: props.definition.options,
  ...(props.definition.searchThreshold !== undefined && {
    searchThreshold: props.definition.searchThreshold
  })
}))

const checkboxModel = computed<ColumnFilterNode<CF> | undefined>({
  get: () =>
    (model.value !== undefined
      ? getTopLevelConditions(model.value as FilterNode).find(
          (node) => node.field === props.definition.checkboxField
        )
      : undefined) as ColumnFilterNode<CF> | undefined,
  set: (value) => {
    model.value = withCheckbox(model.value, value)
  }
})

const flagsDefinition = computed<BooleanGroupFilter<BF>>(() => ({
  type: 'boolean-group',
  groups: props.definition.flags ?? []
}))

const flagsModel = computed<ColumnFilterNode<BF> | undefined>({
  get: () => {
    if (model.value === undefined) {
      return undefined
    }
    const nodes = getColumnNodes(model.value as FilterNode, flagFields.value)
    return (nodes.length > 1 ? { type: 'and', children: nodes } : nodes[0]) as
      | ColumnFilterNode<BF>
      | undefined
  },
  set: (value) => {
    model.value = withFlags(model.value, value)
  }
})
</script>

<template>
  <div class="monitoring-filter-string-input-with-checkbox-list">
    <FilterStringInput v-model="stringInputModel" :definition="stringInputDefinition" />
    <FilterCheckboxList v-model="checkboxModel" :definition="checkboxDefinition" />
    <template v-if="flagsDefinition.groups.length > 0">
      <hr class="monitoring-filter-string-input-with-checkbox-list__separator" />
      <FilterBooleanGroup v-model="flagsModel" :definition="flagsDefinition" />
    </template>
  </div>
</template>

<style scoped>
.monitoring-filter-string-input-with-checkbox-list {
  display: flex;
  flex-direction: column;
}

.monitoring-filter-string-input-with-checkbox-list__separator {
  width: 100%;
  height: var(--dimension-1);
  border: 0;
  background-color: var(--ux-theme-4);
  margin: calc(var(--dimension-1) + var(--dimension-2)) 0;
}
</style>
