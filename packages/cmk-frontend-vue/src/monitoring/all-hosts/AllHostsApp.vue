<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { MonitoringAllHostsApp } from 'cmk-shared-typing/typescript/monitoring/all_hosts'
import { useCmkErrorBoundary } from 'cmk-ui-library/components/CmkErrorBoundary'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { getKeyShortcutServiceInstance } from 'cmk-ui-library/lib/keyShortcuts'
import usePersistentRef from 'cmk-ui-library/lib/usePersistentRef'
import { computed, onBeforeUnmount, onMounted, provide, ref, useTemplateRef } from 'vue'

import { HostApi } from '@/monitoring/shared/api/hosts'
import type { HostEntry, HostRef, HostState } from '@/monitoring/shared/api/types'
import DisplayOptionsPane from '@/monitoring/shared/components/DisplayOptionsPane.vue'
import HostSlideIn from '@/monitoring/shared/components/HostSlideIn.vue'
import { MONITORING_SERVICE } from '@/monitoring/shared/components/MonitoringTableContext'
import TypeToFocusIndicator from '@/monitoring/shared/components/TypeToFocusIndicator.vue'
import {
  fitColumnsToContent,
  useSiteColumnWidth
} from '@/monitoring/shared/components/contentColumns'
import {
  sizeIndicatorColumn,
  useIndicatorColumnWidth
} from '@/monitoring/shared/components/indicatorColumn'
import { sizeStateColumn, useStateIconCount } from '@/monitoring/shared/components/stateColumn'
import {
  timestampColumnsAsShown,
  useCellTextWidth,
  useTimestampColumnWidth
} from '@/monitoring/shared/components/timestampColumns'
import { ACTION_REFRESH_DELAY_MS } from '@/monitoring/shared/constants'
import { sizeActionsColumn, useInlineCustomActionCount } from '@/monitoring/shared/customActions'
import {
  displayOptionsWriter,
  readDisplayOptionsFromUrl,
  seedDisplayOptions
} from '@/monitoring/shared/displayOptionsState/urlState'
import { HOST_TAB_OVERVIEW } from '@/monitoring/shared/hostSlideInTabs'
import { hostRefOf, refKey } from '@/monitoring/shared/objectRefs'
import { DEFAULT_DISPLAY_OPTIONS } from '@/monitoring/shared/types'
import { IMMEDIATE_HOST_COMMAND_IDS, useHostActions } from '@/monitoring/shared/useHostActions'
import { useHostSlideInTabs } from '@/monitoring/shared/useHostSlideInTabs'

import MonitoringExportFeedback from '../shared/components/MonitoringExportFeedback.vue'
import MonitoringHeaderActions from '../shared/components/MonitoringHeaderActions.vue'
import MonitoringLegacyViewButton from '../shared/components/MonitoringLegacyViewButton.vue'
import MonitoringSplitPane from '../shared/components/MonitoringSplitPane.vue'
import MonitoringSurveyLink from '../shared/components/MonitoringSurveyLink.vue'
import MonitoringToolbar from '../shared/components/MonitoringToolbar.vue'
import { rowsToActOn } from '../shared/components/action/actions/remove'
import type { ActionOutcome } from '../shared/components/action/types'
import { InstantReport } from '../shared/export/instantReport'
import { useRowExport } from '../shared/export/useRowExport'
import { buildFilterUrlSchema } from '../shared/filterState/schema'
import {
  filterStateWriter,
  openedByDrillDown,
  readFilterUrlState
} from '../shared/filterState/urlState'
import { useTableKeyboardHelp } from '../shared/keyboardHints'
import {
  buildColumnStorageKey,
  buildDisplayOptionsStorageKey,
  sanitizeDisplayOptions
} from '../shared/services/MonitoringService'
import { buildTableStateSchema } from '../shared/tableState/schema'
import { readTableStateFromUrl, tableStateWriter } from '../shared/tableState/urlState'
import { unappliedFiltersWriter } from '../shared/unappliedFilters'
import {
  type SlideInUrlDescriptor,
  readSlideInFromHash,
  slideInWriter
} from '../shared/urlState/slideInState'
import { useUrlSync } from '../shared/urlState/useUrlSync'
import { useContextMenuKey } from '../shared/useContextMenuKey'
import { useFallbackKeys } from '../shared/useFallbackKeys'
import { useTypeToFocus } from '../shared/useTypeToFocus'
import { buildHostColumnPinning, buildHostColumns } from './columns'
import HostRow from './components/HostRow.vue'
import { HostService } from './services/HostService'

const { _t, _tn } = usei18n()

useTableKeyboardHelp(_t('Open the details of the host in focus'))

const props = defineProps<MonitoringAllHostsApp>()

const {
  permittedActions: hostActions,
  moreActions: moreHostActions,
  rowActions: rowActionButtons,
  registry: actionRegistry,
  loadActionMenu
} = useHostActions(props)

// Checkboxes only make sense where the selection can be acted on, so the permitted-action list
// that decides the action bar decides the select column too.
const mayActOnSelection = hostActions.length + moreHostActions.length > 0

// Only hosts monitored by an edition with multi-tenancy support belong to a customer.
const showCustomer = props.edition === 'ultimatemt'

const columns = buildHostColumns({
  includeSelect: mayActOnSelection,
  showCustomer,
  sites: props.sites,
  showRelations: props.show_relations ?? false,
  showIndicators: props.show_indicators ?? false
})
const columnPinning = buildHostColumnPinning({ includeSelect: mayActOnSelection })

const schema = buildTableStateSchema({
  columns,
  limitTiers: props.limit_tiers,
  mayRemoveLimit: props.may_ignore_hard_limit ?? false,
  // The page always sends its sort, so this is the order it lists in; the API's own default
  // only applies to callers that send none.
  defaultSort: [{ id: 'name', desc: false }]
})
const initialState = readTableStateFromUrl(window.location.search, schema)

const filterSchema = buildFilterUrlSchema(columns)
const initialFilterState = readFilterUrlState(window.location.search, filterSchema)

const hostApi = new HostApi()

const hostService = new HostService(hostApi, getKeyShortcutServiceInstance(), {
  pollIntervalMs: props.poll_interval_ms,
  tableStateSchema: schema,
  columnStorageKey: buildColumnStorageKey({
    view: 'all-hosts',
    site: props.site,
    userId: props.user_id,
    edition: props.edition
  }),
  columns,
  initialState,
  initialFilterState,
  showFilteredColumns: openedByDrillDown(window.location.search),
  quickFilters: [
    {
      label: _t('Unhandled host problems'),
      tooltip: _t(
        'Show only hosts in a problem state (DOWN or UNREACH) that are neither acknowledged nor in a scheduled downtime'
      ),
      filter: {
        type: 'and',
        children: [
          {
            type: 'condition',
            field: 'state',
            op: 'one_of',
            value: ['DOWN', 'UNREACHABLE'] as HostState[]
          },
          { type: 'condition', field: 'acknowledged', op: 'eq', value: false },
          { type: 'condition', field: 'in_downtime', op: 'eq', value: false }
        ]
      }
    }
  ],
  // Every row offers its graphs from the host name and its custom actions, whichever columns are
  // shown.
  rowFields: [
    'graphs_link',
    'custom_icons',
    ...(rowActionButtons.length > 0 ? (['setup_access'] as const) : [])
  ]
})

const indicatorColumnSize = useIndicatorColumnWidth(() => hostService.items.value)
const stateIconCount = useStateIconCount(() => hostService.items.value)
const inlineCustomActions = useInlineCustomActionCount(() => hostService.items.value)
const initialDisplayOptions = readDisplayOptionsFromUrl(window.location.search)
const displayOptions = usePersistentRef(
  buildDisplayOptionsStorageKey({
    view: 'all-hosts',
    site: props.site,
    userId: props.user_id,
    edition: props.edition
  }),
  DEFAULT_DISPLAY_OPTIONS,
  (stored) => seedDisplayOptions(initialDisplayOptions, sanitizeDisplayOptions(stored))
)

const root = useTemplateRef<HTMLElement>('root')

const cellTextWidth = useCellTextWidth(root)

const timestampColumnWidth = useTimestampColumnWidth(() => displayOptions.value, cellTextWidth)

const siteWidth = useSiteColumnWidth(
  props.sites.map((site) => site.id),
  cellTextWidth
)

const tableColumns = computed(() =>
  fitColumnsToContent(
    sizeStateColumn(
      sizeActionsColumn(
        sizeIndicatorColumn(
          timestampColumnsAsShown(
            columns,
            displayOptions.value.timestampFormat,
            timestampColumnWidth.value
          ),
          indicatorColumnSize.value
        ),
        inlineCustomActions.value
      ),
      stateIconCount.value
    ),
    { site_id: siteWidth.value }
  )
)

const toolbar = useTemplateRef<{ focus: () => void }>('toolbar')

const typeToFocus = useTypeToFocus(root)
useFallbackKeys(root, () => root.value?.querySelector<HTMLElement>('.monitoring-table'))
useContextMenuKey(root)

const instantReport = new InstantReport('report_instant_all_hosts.py')

function openInstantReport(): void {
  instantReport.open(hostService.exportColumns(), hostApi.requestBody(hostService.listingParams()))
}

const exportFeedback = useRowExport(hostService, {
  exportEvent: props.export_event,
  build: () => hostService.export(),
  openReport: openInstantReport,
  texts: {
    exporting: _t('Exporting hosts…'),
    notLoaded: _t('The hosts could not be loaded, so nothing was exported.'),
    truncated: (counts, canShowMore) =>
      canShowMore
        ? _t('Exported %{exported} of %{matched} hosts. Show more hosts to export more.', counts)
        : _t(
            'Exported %{exported} of %{matched} hosts. Narrow the filters to export all of them.',
            counts
          )
  }
})

onMounted(() => {
  hostService.onFocusSearch(() => toolbar.value?.focus())
})

onBeforeUnmount(() => {
  hostService.destruct()
})

provide(MONITORING_SERVICE, hostService)

function rowKey(row: HostEntry): string {
  return `${row.site_id}/${row.name}`
}

function hostActionTargets(rows: HostEntry[], actionId: string): HostRef[] {
  return rowsToActOn(rows, actionId).map(hostRefOf)
}

function hostSelectionLabel(count: number): TranslatedString {
  return _tn('Selected host: %{count}', 'Selected hosts: %{count}', count, { count })
}

function hostCountsLabel(selected: number, total: number): TranslatedString {
  return _tn(
    'Selected host: %{selected} | Total hosts: %{total}',
    'Selected hosts: %{selected} | Total hosts: %{total}',
    selected,
    { selected, total }
  )
}

const slideInHost = ref<HostEntry | null>(null)
const slideInTabs = useHostSlideInTabs()
const slideInTabId = slideInTabs.tabId
const revealRelationsRequest = slideInTabs.revealRelationsRequest

function openSlideIn(host: HostEntry, reveal: boolean = false): void {
  if (slideInHost.value === null) {
    hostService.beginAutoPause()
  }
  slideInTabs.open(reveal)
  slideInHost.value = host
}

function closeSlideIn(): void {
  if (slideInHost.value !== null) {
    hostService.endAutoPause()
  }
  slideInHost.value = null
}

// A host is identified by the site it lives on plus its name. The listing this
// URL describes usually carries that row already; when it does not - filtered
// out, or in a state it has since left - the panel is opened from a fetch of
// that one host instead, so a shared link keeps working.
const HOST_SLIDE_IN: SlideInUrlDescriptor<HostEntry, HostRef> = {
  keys: ['host', 'site'],
  defaultTabId: HOST_TAB_OVERVIEW,
  encode: (host) => ({ host: host.name, site: host.site_id }),
  decode: (params) => {
    const name = params['host']
    const siteId = params['site']
    return name === undefined || name === '' || siteId === undefined || siteId === ''
      ? null
      : { site_id: siteId, name }
  },
  matches: (host, identity) => host.name === identity.name && host.site_id === identity.site_id,
  load: async (identity) => hostApi.fetchHost(identity)
}

useUrlSync([
  tableStateWriter(hostService, schema),
  filterStateWriter(hostService),
  unappliedFiltersWriter(),
  displayOptionsWriter(displayOptions),
  slideInWriter({
    descriptor: HOST_SLIDE_IN,
    service: hostService,
    current: slideInHost,
    tabId: slideInTabId,
    initial: readSlideInFromHash(HOST_SLIDE_IN, window.location.hash),
    open: openSlideIn,
    close: closeSlideIn
  })
])

function onActionPerformed(result: ActionOutcome): void {
  if (result.variant === 'success') {
    hostService.refresh(ACTION_REFRESH_DELAY_MS)
  }
}

// eslint-disable-next-line @typescript-eslint/naming-convention
const { CmkErrorBoundary } = useCmkErrorBoundary()
</script>

<template>
  <CmkErrorBoundary>
    <MonitoringHeaderActions :teleport-target="header_teleport_target">
      <MonitoringSurveyLink url="https://survey.checkmk.com/index.php/393543?lang=en" />
      <MonitoringLegacyViewButton
        v-if="legacy_view_button"
        :title="legacy_view_button.title"
        :url="legacy_view_button.url"
      />
    </MonitoringHeaderActions>
    <div ref="root" class="monitoring-all-hosts-app">
      <MonitoringToolbar
        ref="toolbar"
        :service="hostService"
        :unapplied-filters="unapplied_filters"
        :dropped-filters="dropped_filters"
        :search-placeholder="_t('Search hosts…')"
      />
      <MonitoringExportFeedback v-model="exportFeedback" />
      <MonitoringSplitPane
        :text-wrapping="displayOptions.textWrapping"
        :service="hostService"
        :actions="actionRegistry"
        :bulk-actions="hostActions"
        :more-actions="moreHostActions"
        :columns="tableColumns"
        :column-pinning="columnPinning"
        :get-row-key="rowKey"
        :open-row="openSlideIn"
        :get-action-target="hostRefOf"
        :get-target-key="refKey"
        :get-action-targets="hostActionTargets"
        :immediate-action-ids="IMMEDIATE_HOST_COMMAND_IDS"
        :selection-label="hostSelectionLabel"
        :actions-label="_t('Actions for selected hosts')"
        :counts-label="hostCountsLabel"
        @performed="onActionPerformed"
      >
        <template #row="{ row, tableRow, onCommand }">
          <HostRow
            :row="row"
            :table-row="tableRow"
            :row-actions="rowActionButtons"
            :load-action-menu="loadActionMenu"
            :display-options="displayOptions"
            @open="openSlideIn"
            @command="onCommand"
          />
        </template>
        <template #display-options="{ close }">
          <DisplayOptionsPane
            :model-value="displayOptions"
            @submit="
              (value) => {
                displayOptions = value
                close()
              }
            "
            @cancel="close"
          />
        </template>
      </MonitoringSplitPane>
      <HostSlideIn
        :display-options="displayOptions"
        :active-tab-id="slideInTabId"
        :host="slideInHost"
        :reveal-relations-request="revealRelationsRequest"
        value-clicks="narrow-listing"
        :actions="actionRegistry"
        :row-actions="rowActionButtons"
        :permitted-actions="hostActions"
        :load-action-menu="loadActionMenu"
        @update:active-tab-id="slideInTabs.selectTab"
        @close="closeSlideIn"
        @performed="onActionPerformed"
      />
      <TypeToFocusIndicator
        :buffer="typeToFocus.buffer.value"
        :index="typeToFocus.index.value"
        :count="typeToFocus.count.value"
      />
    </div>
  </CmkErrorBoundary>
</template>

<style scoped lang="scss">
@use '@/monitoring/shared/components/monitoringLayout' as layout;

.monitoring-all-hosts-app {
  @include layout.app-root;
}
</style>
