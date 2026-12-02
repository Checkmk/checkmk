<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts" generic="Row">
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkScrollContainer from 'cmk-ui-library/components/CmkScrollContainer.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, watch } from 'vue'

import { PREVIEW_LIMIT, previewRows } from './serviceDetailsPreview'

const { _t } = usei18n()

const {
  title,
  rows,
  rowKey,
  isFlagged = () => false
} = defineProps<{
  title: string
  rows: Row[]
  rowKey: (row: Row, index: number) => string
  /** Rows marked as having a problem */
  isFlagged?: (row: Row) => boolean
}>()

defineSlots<{
  /** The rows of the details: `dt`/`dd` pairs */
  details(props: { row: Row; index: number }): unknown
  'title-suffix'?(): unknown
}>()

// Kept across refreshes of the rows, so an expanded list stays expanded while the user types
const showAll = defineModel<boolean>('showAll', { default: false })

watch(
  () => rows.length <= PREVIEW_LIMIT,
  (fitsPreview) => {
    if (fitsPreview) {
      showAll.value = false
    }
  }
)

const visibleRows = computed(() => previewRows(rows, showAll.value))
</script>

<template>
  <div class="mode-custom-services-service-details-table">
    <div class="mode-custom-services-service-details-table__header">
      <span class="mode-custom-services-service-details-table__title-row">
        <CmkHeading type="h4" class="mode-custom-services-service-details-table__title">{{
          title
        }}</CmkHeading>
        <slot name="title-suffix" />
      </span>
      <CmkButton
        v-if="rows.length > PREVIEW_LIMIT"
        variant="text"
        size="small"
        @click="showAll = !showAll"
      >
        {{ showAll ? _t('show preview') : _t('show all') }}
      </CmkButton>
    </div>
    <CmkScrollContainer
      max-height="320px"
      class="mode-custom-services-service-details-table__scroll"
    >
      <table class="mode-custom-services-service-details-table__table">
        <colgroup>
          <col class="mode-custom-services-service-details-table__col--number" />
          <col />
        </colgroup>
        <thead>
          <tr>
            <th>#</th>
            <th>{{ _t('Details') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(row, index) in visibleRows"
            :key="rowKey(row, index)"
            :class="{ 'mode-custom-services-service-details-table__row--flagged': isFlagged(row) }"
          >
            <td class="mode-custom-services-service-details-table__number">{{ index + 1 }}</td>
            <td>
              <dl class="mode-custom-services-service-details-table__details">
                <slot name="details" :row="row" :index="index" />
              </dl>
            </td>
          </tr>
        </tbody>
      </table>
    </CmkScrollContainer>
  </div>
</template>

<style scoped>
.mode-custom-services-service-details-table {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-3);
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
}

.mode-custom-services-service-details-table__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--dimension-4);
}

.mode-custom-services-service-details-table__title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--dimension-3);
}

.mode-custom-services-service-details-table__title {
  font-weight: var(--font-weight-bold);
  text-transform: uppercase;
}

.mode-custom-services-service-details-table__scroll {
  border: 1px solid var(--ux-theme-6, rgb(255 255 255 / 10%));
}

.mode-custom-services-service-details-table__table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  text-align: left;

  th,
  td {
    padding: var(--dimension-4);
    vertical-align: top;
  }

  th {
    font-weight: var(--font-weight-bold);
  }

  tr {
    border-bottom: 1px solid var(--ux-theme-6, rgb(255 255 255 / 10%));
  }

  tbody tr:last-child {
    border-bottom: none;
  }
}

.mode-custom-services-service-details-table__row--flagged td:first-child {
  box-shadow: inset 3px 0 0 var(--color-danger);
}

.mode-custom-services-service-details-table__col--number {
  width: 40px;
}

.mode-custom-services-service-details-table__number {
  font-weight: var(--font-weight-bold);
}

.mode-custom-services-service-details-table__details {
  display: grid;
  grid-template-columns: max-content 1fr;
  align-items: center;
  gap: var(--dimension-2) var(--dimension-4);
  margin: 0;

  :slotted(dt) {
    color: var(--font-color-dimmed);
  }

  :slotted(dd) {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--dimension-3);
    margin: 0;
  }
}
</style>
