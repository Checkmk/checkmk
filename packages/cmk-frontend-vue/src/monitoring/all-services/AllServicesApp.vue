<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { MonitoringAllServicesApp } from 'cmk-shared-typing/typescript/monitoring/all_services'
import { useCmkErrorBoundary } from 'cmk-ui-library/components/CmkErrorBoundary'
import usei18n from 'cmk-ui-library/lib/i18n'
import { getKeyShortcutServiceInstance } from 'cmk-ui-library/lib/keyShortcuts'
import usePersistentRef from 'cmk-ui-library/lib/usePersistentRef'
import { computed, onBeforeUnmount, onMounted, provide, ref, useTemplateRef } from 'vue'

import { uncapNameWithoutSummary } from '@/monitoring/host-services/columns'
import HostServicesRow from '@/monitoring/host-services/components/HostServicesRow.vue'
import ServiceSlideIn, {
  SERVICE_GRAPHS_TAB_ID
} from '@/monitoring/host-services/components/ServiceSlideIn.vue'
import type { HostRef, ServiceEntry, ServiceRef } from '@/monitoring/shared/api/types'
import DisplayOptionsPane from '@/monitoring/shared/components/DisplayOptionsPane.vue'
import HostSlideIn, {
  type HostSlideInSubject
} from '@/monitoring/shared/components/HostSlideIn.vue'
import MonitoringExportFeedback from '@/monitoring/shared/components/MonitoringExportFeedback.vue'
import MonitoringHeaderActions from '@/monitoring/shared/components/MonitoringHeaderActions.vue'
import MonitoringLegacyViewButton from '@/monitoring/shared/components/MonitoringLegacyViewButton.vue'
import MonitoringSplitPane from '@/monitoring/shared/components/MonitoringSplitPane.vue'
import MonitoringSurveyLink from '@/monitoring/shared/components/MonitoringSurveyLink.vue'
import { MONITORING_SERVICE } from '@/monitoring/shared/components/MonitoringTableContext'
import MonitoringToolbar from '@/monitoring/shared/components/MonitoringToolbar.vue'
import TypeToFocusIndicator from '@/monitoring/shared/components/TypeToFocusIndicator.vue'
import { rowsToActOn } from '@/monitoring/shared/components/action/actions/remove'
import { RESCHEDULE_ACTION_ID } from '@/monitoring/shared/components/action/actions/reschedule'
import type { ActionOutcome } from '@/monitoring/shared/components/action/types'
import type { CellAction } from '@/monitoring/shared/components/cell/ActionsCell.vue'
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
import { useRowExport } from '@/monitoring/shared/export/useRowExport'
import { buildFilterUrlSchema } from '@/monitoring/shared/filterState/schema'
import {
  filterStateWriter,
  openedByDrillDown,
  readFilterUrlState
} from '@/monitoring/shared/filterState/urlState'
import { HOST_TAB_OVERVIEW } from '@/monitoring/shared/hostSlideInTabs'
import { useTableKeyboardHelp } from '@/monitoring/shared/keyboardHints'
import {
  hostRefOfService,
  refKey,
  serviceCommand,
  serviceRefOf
} from '@/monitoring/shared/objectRefs'
import {
  buildColumnStorageKey,
  buildDisplayOptionsStorageKey,
  sanitizeDisplayOptions
} from '@/monitoring/shared/services/MonitoringService'
import { useServiceListing } from '@/monitoring/shared/services/useServiceListing'
import { buildTableStateSchema } from '@/monitoring/shared/tableState/schema'
import { readTableStateFromUrl, tableStateWriter } from '@/monitoring/shared/tableState/urlState'
import { DEFAULT_DISPLAY_OPTIONS } from '@/monitoring/shared/types'
import { unappliedFiltersWriter } from '@/monitoring/shared/unappliedFilters'
import {
  type SlideInListing,
  type SlideInUrlDescriptor,
  exactPattern,
  readSlideInFromHash,
  slideInWriter
} from '@/monitoring/shared/urlState/slideInState'
import { useUrlSync } from '@/monitoring/shared/urlState/useUrlSync'
import { useContextMenuKey } from '@/monitoring/shared/useContextMenuKey'
import { useFallbackKeys } from '@/monitoring/shared/useFallbackKeys'
import { useHostActions } from '@/monitoring/shared/useHostActions'
import { IMMEDIATE_SERVICE_COMMAND_IDS } from '@/monitoring/shared/useServiceActions'
import { useTypeToFocus } from '@/monitoring/shared/useTypeToFocus'

import { AllServicesApi } from './api/services'
import { buildAllServicesColumnPinning, distinguishesSites, useAllServicesColumns } from './columns'
import { useHostColumnWidth } from './hostColumn'
import { AllServicesService } from './services/AllServicesService'

const { _t } = usei18n()

useTableKeyboardHelp(_t('Open the details of the service in focus'))

const props = defineProps<MonitoringAllServicesApp>()

const serviceListing = useServiceListing(props, 'all-hosts')

const aiExplain = props.ai_explain ?? false

const columns = useAllServicesColumns({
  includeSelect: serviceListing.mayActOnSelection,
  sites: props.sites,
  showIndicators: props.show_indicators ?? false
})
const columnPinning = buildAllServicesColumnPinning({
  includeSelect: serviceListing.mayActOnSelection
})

const schema = buildTableStateSchema({
  columns,
  limitTiers: props.limit_tiers,
  mayRemoveLimit: props.may_ignore_hard_limit ?? false,
  // Sorting by the site first would number the sort of the shown columns from 2 when the site
  // column is hidden.
  defaultSort: [
    ...(distinguishesSites(props.sites) ? [{ id: 'site_id', desc: false }] : []),
    { id: 'host_name', desc: false },
    { id: 'name', desc: false }
  ]
})
const initialState = readTableStateFromUrl(window.location.search, schema)

const filterSchema = buildFilterUrlSchema(columns)
const initialFilterState = readFilterUrlState(window.location.search, filterSchema)

const servicesApi = new AllServicesApi()

const allServicesService = new AllServicesService(servicesApi, getKeyShortcutServiceInstance(), {
  pollIntervalMs: props.poll_interval_ms,
  tableStateSchema: schema,
  columnStorageKey: buildColumnStorageKey({
    view: 'all-services',
    site: props.site,
    userId: props.user_id,
    edition: props.edition
  }),
  columns,
  initialState,
  initialFilterState,
  showFilteredColumns: openedByDrillDown(window.location.search),
  quickFilters: serviceListing.quickFilters
})

const indicatorColumnSize = useIndicatorColumnWidth(() => allServicesService.items.value)
const stateIconCount = useStateIconCount(() => allServicesService.items.value)
const inlineCustomActions = useInlineCustomActionCount(() => allServicesService.items.value)
const initialDisplayOptions = readDisplayOptionsFromUrl(window.location.search)
const displayOptions = usePersistentRef(
  buildDisplayOptionsStorageKey({
    view: 'all-services',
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

const hostColumnWidth = useHostColumnWidth(allServicesService, cellTextWidth)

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
            uncapNameWithoutSummary(columns, allServicesService.columnVisibility.value),
            displayOptions.value.timestampFormat,
            timestampColumnWidth.value
          ),
          indicatorColumnSize.value
        ),
        inlineCustomActions.value
      ),
      stateIconCount.value
    ),
    { host_name: hostColumnWidth.value, site_id: siteWidth.value }
  )
)

const toolbar = useTemplateRef<{ focus: () => void }>('toolbar')

const typeToFocus = useTypeToFocus(root)
useFallbackKeys(root, () => root.value?.querySelector<HTMLElement>('.monitoring-table'))
useContextMenuKey(root)

const exportFeedback = useRowExport(allServicesService, {
  exportEvent: props.export_event,
  build: () => allServicesService.export(),
  texts: serviceListing.exportTexts
})

onMounted(() => {
  allServicesService.onFocusSearch(() => toolbar.value?.focus())
})

onBeforeUnmount(() => {
  allServicesService.destruct()
})

provide(MONITORING_SERVICE, allServicesService)

function rowKey(row: ServiceEntry): string {
  return JSON.stringify([row.site_id, row.host_name, row.name])
}

const slideInService = ref<ServiceEntry | null>(null)
const slideInTabId = ref<string | undefined>(undefined)
const NO_HOST: HostRef = { name: '', site_id: '' }
const slideInHost = computed<HostRef>(() =>
  slideInService.value === null ? NO_HOST : hostRefOfService(slideInService.value)
)

// A row offers the parameters of its service in its menu alone. Whether the user may open them
// depends on the host, so it is asked when a menu opens rather than for every row listed. The
// slide-in shows them in its header, so its menu does not ask.
const ROW_MENU_OPTIONS = { includeSetupLinks: true } as const

function loadSlideInActionMenu(service: string): Promise<CellAction[]> {
  return serviceListing.loadActionMenu(slideInHost.value, service)
}

function openServiceSlideIn(service: ServiceEntry): void {
  closeHostSlideIn()
  if (slideInService.value === null) {
    allServicesService.beginAutoPause()
  }
  slideInService.value = service
}

function openServiceGraphs(service: ServiceEntry): void {
  slideInTabId.value = SERVICE_GRAPHS_TAB_ID
  openServiceSlideIn(service)
}

function closeServiceSlideIn(): void {
  if (slideInService.value !== null) {
    allServicesService.endAutoPause()
  }
  slideInService.value = null
}

const hostActions = useHostActions({
  ...props,
  actions: props.host_actions ?? [],
  links: props.host_links ?? []
})
const slideInHostEntry = ref<HostSlideInSubject | null>(null)
const hostSlideInTabId = ref<string | undefined>(undefined)

function openHostSlideIn(entry: HostSlideInSubject): void {
  closeServiceSlideIn()
  if (slideInHostEntry.value === null) {
    allServicesService.beginAutoPause()
  }
  slideInHostEntry.value = entry
}

function closeHostSlideIn(): void {
  if (slideInHostEntry.value !== null) {
    allServicesService.endAutoPause()
  }
  slideInHostEntry.value = null
  hostSlideInTabId.value = undefined
}

const SERVICE_SLIDE_IN: SlideInUrlDescriptor<ServiceEntry, ServiceRef> = {
  keys: ['host', 'site', 'service'],
  defaultTabId: 'overview',
  encode: (service) => ({ host: service.host_name, site: service.site_id, service: service.name }),
  decode: (params) => {
    const name = params['host']
    const siteId = params['site']
    const description = params['service']
    if (!name || !siteId || !description) {
      return null
    }
    return serviceRefOf({ site_id: siteId, name }, description)
  },
  matches: (service, identity) =>
    service.name === identity.description &&
    service.host_name === identity.host.name &&
    service.site_id === identity.host.site_id,
  load: async (identity) => {
    const response = await servicesApi.fetchServices({
      filter: {
        type: 'and',
        children: [
          { type: 'condition', field: 'site_id', op: 'one_of', value: [identity.host.site_id] },
          {
            type: 'condition',
            field: 'host_name',
            op: 'matches',
            value: exactPattern(identity.host.name)
          },
          {
            type: 'condition',
            field: 'name',
            op: 'matches',
            value: exactPattern(identity.description)
          }
        ]
      },
      limit: 1
    })
    return response.services.find((service) => SERVICE_SLIDE_IN.matches(service, identity)) ?? null
  }
}

const HOST_SLIDE_IN: SlideInUrlDescriptor<HostSlideInSubject, HostRef> = {
  keys: ['slide_in_host', 'slide_in_site'],
  tabKey: 'host_tab',
  defaultTabId: HOST_TAB_OVERVIEW,
  encode: (entry) => ({ slide_in_host: entry.name, slide_in_site: entry.site_id }),
  decode: (params) => {
    const name = params['slide_in_host']
    const siteId = params['slide_in_site']
    return name === undefined || name === '' || siteId === undefined || siteId === ''
      ? null
      : { name, site_id: siteId }
  },
  matches: (entry, identity) => entry.name === identity.name && entry.site_id === identity.site_id,
  load: (identity) => Promise.resolve({ name: identity.name, site_id: identity.site_id })
}

const hostListing: SlideInListing<HostSlideInSubject> = {
  hasLoaded: allServicesService.hasLoaded,
  items: computed<HostSlideInSubject[]>(() => []),
  revealRow: () => {}
}

useUrlSync([
  tableStateWriter(allServicesService, schema),
  filterStateWriter(allServicesService),
  unappliedFiltersWriter(),
  displayOptionsWriter(displayOptions),
  slideInWriter({
    descriptor: SERVICE_SLIDE_IN,
    service: allServicesService,
    current: slideInService,
    tabId: slideInTabId,
    initial: readSlideInFromHash(SERVICE_SLIDE_IN, window.location.hash),
    open: openServiceSlideIn,
    close: closeServiceSlideIn
  }),
  slideInWriter({
    descriptor: HOST_SLIDE_IN,
    service: hostListing,
    current: slideInHostEntry,
    tabId: hostSlideInTabId,
    initial: readSlideInFromHash(HOST_SLIDE_IN, window.location.hash),
    open: openHostSlideIn,
    close: closeHostSlideIn
  })
])

function serviceRef(row: ServiceEntry): ServiceRef {
  return serviceRefOf(hostRefOfService(row), row.name)
}

function serviceActionTargets(rows: ServiceEntry[], actionId: string): ServiceRef[] {
  if (actionId !== RESCHEDULE_ACTION_ID) {
    return rowsToActOn(rows, actionId).map(serviceRef)
  }
  const targets = new Map<string, ServiceRef>()
  for (const row of rows) {
    const description = row.reschedule?.target
    if (description !== undefined) {
      const target = serviceRefOf(hostRefOfService(row), description)
      targets.set(JSON.stringify([target.host.site_id, target.host.name, description]), target)
    }
  }
  return [...targets.values()]
}

function onActionPerformed(result: ActionOutcome): void {
  if (result.variant === 'success') {
    allServicesService.refresh(ACTION_REFRESH_DELAY_MS)
  }
}

// eslint-disable-next-line @typescript-eslint/naming-convention
const { CmkErrorBoundary } = useCmkErrorBoundary()
</script>

<template>
  <CmkErrorBoundary>
    <MonitoringHeaderActions :teleport-target="header_teleport_target">
      <MonitoringSurveyLink
        v-if="legacy_view_button?.survey_url"
        :url="legacy_view_button.survey_url"
      />
      <MonitoringLegacyViewButton
        v-if="legacy_view_button"
        :title="legacy_view_button.title"
        :url="legacy_view_button.url"
      />
    </MonitoringHeaderActions>
    <div ref="root" class="monitoring-all-services-app">
      <MonitoringToolbar
        ref="toolbar"
        :service="allServicesService"
        :unapplied-filters="unapplied_filters"
        :dropped-filters="dropped_filters"
        :search-placeholder="_t('Search services and hosts…')"
      />
      <MonitoringExportFeedback v-model="exportFeedback" />
      <MonitoringSplitPane
        :text-wrapping="displayOptions.textWrapping"
        :service="allServicesService"
        :actions="serviceListing.registry"
        :bulk-actions="serviceListing.permittedActions"
        :more-actions="serviceListing.moreActions"
        :columns="tableColumns"
        :column-pinning="columnPinning"
        :get-row-key="rowKey"
        :open-row="openServiceSlideIn"
        :get-action-target="serviceRef"
        :get-target-key="refKey"
        :get-action-targets="serviceActionTargets"
        :immediate-action-ids="IMMEDIATE_SERVICE_COMMAND_IDS"
        :selection-label="serviceListing.selectionLabel"
        :actions-label="_t('Actions for selected services')"
        :counts-label="serviceListing.countsLabel"
        @performed="onActionPerformed"
      >
        <template #row="{ row, tableRow, onCommand }">
          <HostServicesRow
            :row="row"
            :table-row="tableRow"
            :may-reschedule="serviceListing.mayReschedule"
            :load-action-menu="
              (service: string) =>
                serviceListing.loadActionMenu(hostRefOfService(row), service, ROW_MENU_OPTIONS)
            "
            :display-options="displayOptions"
            @open="openServiceSlideIn(row)"
            @open-graphs="openServiceGraphs(row)"
            @open-host="openHostSlideIn"
            @command="(command) => onCommand(serviceCommand(hostRefOfService(row), command))"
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
      <ServiceSlideIn
        v-model:active-tab-id="slideInTabId"
        :display-options="displayOptions"
        :service="slideInService"
        :host="slideInHost"
        :ai-explain="aiExplain"
        :actions="serviceListing.registry"
        :permitted-actions="serviceListing.permittedActions"
        :load-action-menu="loadSlideInActionMenu"
        @close="closeServiceSlideIn"
        @performed="onActionPerformed"
      />
      <HostSlideIn
        v-model:active-tab-id="hostSlideInTabId"
        :display-options="displayOptions"
        :host="slideInHostEntry"
        :actions="hostActions.registry"
        :row-actions="hostActions.rowActions"
        :permitted-actions="hostActions.permittedActions"
        :load-action-menu="hostActions.loadActionMenu"
        value-clicks="open-host-list"
        @close="closeHostSlideIn"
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

.monitoring-all-services-app {
  @include layout.app-root;
}
</style>
