<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Everything monitoring knows about one object, next to the map it sits on.

The map answers "what is wrong"; this answers "what exactly, and what do I do
about it". It slides in over the map rather than replacing it, because the
answer often is another object on the same map -- so it is a side panel of the
map, not a dialog: the map stays readable and clickable while it is open.

This is the shell: it holds what the object *is* -- the streamed state, the
details fetched on demand, the group members, the metric semantics -- and hands
each tab what that tab shows. Which facts are worth stating, and how, belongs
to the tabs. A tab only appears when it has something in it.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkTabs, { CmkTab, CmkTabContent } from 'cmk-ui-library/components/CmkTabs'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'

import type { CommandVerb } from '@/maps/api/session'
import ObjectActionModal from '@/maps/map/commands/ObjectActionModal.vue'
import { useObjectActions } from '@/maps/map/commands/useObjectActions'
import { useMetricInfo } from '@/maps/map/composables/useMetricInfo'
import { metricTitlesOf, metricUnitsOf } from '@/maps/map/composables/useMetricUnits'
import { useAuth } from '@/maps/services/context'
import MapsConfirmDialog from '@/maps/shared/components/MapsConfirmDialog.vue'
import type { CommandTarget, GroupMember, MapElement, ObjectState } from '@/maps/types/api'
import { objectTypeLabel } from '@/maps/utils/dropdownOptions'
import { buildCheckmkUrl, stripCheckmkBase } from '@/maps/utils/mapNavigation'
import { getEffectiveObjectType } from '@/maps/utils/naming'
import { isProblemState } from '@/maps/utils/problemState'
import { stateColorVar } from '@/maps/utils/stateColors'
import { objectName } from '@/maps/utils/template'

import { activityCount, activityTabLabel } from './activityFacts'
import DetailActions from './components/DetailActions.vue'
import DetailActivityTab from './components/DetailActivityTab.vue'
import DetailAggregationSection from './components/DetailAggregationSection.vue'
import DetailContextTab from './components/DetailContextTab.vue'
import DetailHeader from './components/DetailHeader.vue'
import DetailMembersTab from './components/DetailMembersTab.vue'
import DetailPerformanceTab from './components/DetailPerformanceTab.vue'
import DetailStatusTab from './components/DetailStatusTab.vue'
import { useAggregationDetail } from './composables/useAggregationDetail'
import { memberState, useGroupMembers } from './composables/useGroupMembers'
import { useNowTicker } from './composables/useNowTicker'
import { useObjectDetailsFetch } from './composables/useObjectDetailsFetch'
import { usePerformanceHistory } from './composables/usePerformanceHistory'
import { usePerformanceMetrics } from './composables/usePerformanceMetrics'
import { useSummaryChips } from './composables/useSummaryChips'
import { hasContextFacts } from './contextFacts'
import { severityKindOf, sinceText } from './statusFacts'

const props = defineProps<{
  object: MapElement | null
  state?: ObjectState | undefined
  checkmkUrl?: string | null
  /** The map's connection, for the details this drawer fetches itself. */
  connectionId?: string | null
  /** The map the object is on, for the members of a geo map bundle. */
  mapName?: string | null
  /**
   * Host names on this map. A topology entry naming one of them can be
   * followed on the map; the others are only names.
   */
  selectableHosts?: string[]
  /** Hosts on this map known to be up, which an unreachable host is not cut off through. */
  hostsUp?: ReadonlySet<string> | undefined
  /**
   * Whether this drawer is on a surface nobody is operating -- a kiosk wall, the
   * settings live preview. Not whether the map's definition can be edited: a
   * built-in map is read-only to the editor and still a place to acknowledge a
   * problem from.
   */
  unattended?: boolean
}>()

const emit = defineEmits<{
  close: []
  /**
   * A host was picked out of the drawer -- from the topology, a group's members
   * or an aggregation's leaves. ``seed`` carries a state for targets that never
   * enter the map's own state stream, so the drawer they open is not blank.
   */
  'select-host': [
    hostName: string,
    serviceDescription?: string | null,
    seed?: Omit<ObjectState, 'object_id'> | null
  ]
  /** Acknowledge the real hosts/services contributing to an aggregation. */
  'bulk-acknowledge': [targets: CommandTarget[]]
}>()

const { _t } = usei18n()
const auth = useAuth()

const nowMs = useNowTicker()

const canCommand = (verb: CommandVerb): boolean => !props.unattended && auth.mayCommand(verb)

// Long output, comments, downtimes and topology are large and rarely change, so
// they are fetched for the open object rather than streamed with its state.
const { details } = useObjectDetailsFetch({
  object: () => props.object,
  connectionId: () => props.connectionId
})

// Checkmk's own display semantics for this check -- its Perf-O-Meter, its
// registered units and titles -- so the performance tab reads the way the
// Checkmk GUI does rather than inventing its own formatting.
const { info: metricInfo } = useMetricInfo({
  connectionId: () => props.object?.connection_id ?? props.connectionId,
  hostName: () => props.object?.host_name,
  serviceDescription: () => props.object?.service_description,
  perfData: () => props.state?.perf_data,
  checkCommand: () => props.state?.check_command,
  enabled: () => !!props.object?.host_name && !!props.object?.service_description
})
const perfometer = computed(() => metricInfo.value?.perfometer ?? null)

const {
  groupMembers,
  membersTruncated,
  loadingMembers,
  memberSearch,
  onlyProblems,
  filteredMembers,
  visibleMembers,
  truncatedMemberCount,
  memberCount,
  memberChips,
  memberStateTone,
  memberStateBadge,
  isGroup
} = useGroupMembers({
  object: () => props.object,
  connectionId: () => props.connectionId,
  mapName: () => props.mapName,
  state: () => props.state
})

const {
  perfRows,
  mainMetric,
  mainPerfRow,
  otherPerfRows,
  mainHeadline,
  longOutputRows,
  longOutputText
} = usePerformanceMetrics({
  state: () => props.state,
  details,
  perfometer,
  metricUnits: computed(() => metricUnitsOf(metricInfo.value)),
  metricTitles: computed(() => metricTitlesOf(metricInfo.value))
})

const showPerformanceTab = computed(() => perfRows.value.length > 0 || !!longOutputText.value)

const { historyData, mainHistoryKey, mainThresholds, HISTORY_MINUTES } = usePerformanceHistory({
  object: () => props.object,
  connectionId: () => props.connectionId,
  mainMetric,
  showPerformanceTab: () => showPerformanceTab.value
})

const isSite = computed(() => props.object?.type === 'site')

const actions = useObjectActions({
  object: () => props.object,
  state: () => props.state,
  checkmkUrl: () => props.checkmkUrl
})

// A dynamic group's scope is the hosts it covers -- which are its members.
const dyngroupHosts = computed<string[] | null>(() => {
  // Hosts left out of a long list would be left out of the views the chips link to.
  if (props.object?.type !== 'dyngroup' || membersTruncated.value) {
    return null
  }
  const hosts = [...new Set(groupMembers.value.map((member) => member.host).filter(Boolean))]
  return hosts.length ? hosts : null
})

const { serviceChips, hostChips } = useSummaryChips({
  object: () => props.object,
  state: () => props.state,
  checkmkUrl: () => props.checkmkUrl,
  dyngroupHosts: () => dyngroupHosts.value
})

const {
  checkmkSetupUrlFull,
  aggregationSummary,
  aggregationView,
  aggregationViewOptions,
  setAggregationView,
  aggregationListRows,
  aggregationListMultiHost,
  activeChips,
  onAggregationLeafClick,
  aggregationProblemLeaves,
  onBulkAcknowledgeClick
} = useAggregationDetail({
  object: () => props.object,
  state: () => props.state,
  checkmkUrl: () => props.checkmkUrl,
  connectionId: () => props.connectionId,
  onSelectHost: (host, service, seed) => emit('select-host', host, service, seed),
  onBulkAcknowledge: (targets) => emit('bulk-acknowledge', targets)
})

function onSelectMember(member: GroupMember): void {
  emit('select-host', member.host, member.service || null, memberState(member))
}

const displayName = computed(() => (props.object ? objectName(props.object, props.state) : ''))
const typeLabel = computed(() =>
  props.object ? objectTypeLabel(getEffectiveObjectType(props.object), _t) : ''
)
const severityKind = computed(() => severityKindOf(props.state))

const checkmkUrlFull = computed(() =>
  props.object
    ? buildCheckmkUrl(props.object, props.checkmkUrl ?? null, props.state?.site_id)
    : null
)

// A site drawer's one action is Checkmk's service-problems view scoped to that
// site. Its own defaults (CRIT/WARN/UNKN) are exactly what is wanted here, so
// only the scope is passed.
const siteProblemsUrl = computed(() => {
  if (props.object?.type !== 'site' || !props.checkmkUrl) {
    return null
  }
  const siteId = props.object.host_name ?? props.state?.site_id
  if (!siteId) {
    return null
  }
  const params = new URLSearchParams({ view_name: 'svcproblems', site: siteId })
  return `${stripCheckmkBase(props.checkmkUrl)}/check_mk/view.py?${params}`
})

const activeTab = ref('status')

// A different object may not have the tab the previous one was read on, and
// landing on an empty pane reads as a broken drawer.
watch([() => props.object?.host_name, () => props.object?.service_description], () => {
  activeTab.value = 'status'
})

const tabShown = computed<Record<string, boolean>>(() => ({
  status: true,
  performance: showPerformanceTab.value,
  context: hasContextFacts(details.value, _t),
  members: isGroup.value,
  activity: activityCount(details.value) > 0
}))

// The open tab can go too, e.g. once its last downtime is removed.
watch(tabShown, (shown) => {
  if (!shown[activeTab.value]) {
    activeTab.value = 'status'
  }
})

// Focus moves in on open and back out on close, so a keyboard user lands in the
// drawer and returns to the object they opened it from.
const drawer = useTemplateRef<HTMLElement>('drawer')
let lastFocused: HTMLElement | null = null
watch(
  () => !!props.object,
  async (isOpen) => {
    if (isOpen) {
      lastFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null
      await nextTick()
      drawer.value?.focus()
    } else {
      lastFocused?.focus()
      lastFocused = null
    }
  },
  { immediate: true }
)

const accentStyle = computed(() => ({
  '--maps-detail-drawer-accent': props.state
    ? stateColorVar(props.state.state)
    : 'var(--default-border-color)'
}))
</script>

<template>
  <Transition
    enter-from-class="maps-detail-drawer__slide-enter-from"
    enter-active-class="maps-detail-drawer__slide-enter-active"
    leave-to-class="maps-detail-drawer__slide-leave-to"
    leave-active-class="maps-detail-drawer__slide-leave-active"
  >
    <aside
      v-if="object"
      ref="drawer"
      class="maps-detail-drawer"
      :class="`maps-detail-drawer--${severityKind}`"
      :style="accentStyle"
      :aria-label="displayName"
      tabindex="-1"
      @keydown.esc="emit('close')"
    >
      <div class="maps-detail-drawer__severity-bar" />

      <DetailHeader
        :name="displayName"
        :type-label="typeLabel"
        :state="state"
        :since="sinceText(state, nowMs, _t)"
        :checkmk-url="checkmkUrlFull"
        :setup-url="checkmkSetupUrlFull"
        @close="emit('close')"
      />

      <div v-if="state" class="maps-detail-drawer__body">
        <CmkTabs v-model="activeTab" class="maps-detail-drawer__tabs">
          <template #tabs>
            <CmkTab id="status">{{ _t('Status') }}</CmkTab>
            <CmkTab v-if="tabShown.performance" id="performance">{{ _t('Performance') }}</CmkTab>
            <CmkTab v-if="tabShown.context" id="context">{{ _t('Context') }}</CmkTab>
            <CmkTab v-if="tabShown.members" id="members">
              <span class="maps-detail-drawer__tab-with-count">
                {{ _t('Members') }}
                <span v-if="memberCount !== null" class="maps-detail-drawer__tab-count">{{
                  memberCount
                }}</span>
              </span>
            </CmkTab>
            <CmkTab v-if="tabShown.activity" id="activity">
              <span class="maps-detail-drawer__tab-with-count">
                {{ activityTabLabel(details, _t) }}
                <span class="maps-detail-drawer__tab-count">{{ activityCount(details) }}</span>
              </span>
            </CmkTab>
          </template>

          <template #tab-contents>
            <CmkTabContent id="status" spacing="none">
              <DetailStatusTab
                :object="object"
                :state="state"
                :details="details"
                :display-name="displayName"
                :checkmk-url="checkmkUrl"
                :host-chips="hostChips"
                :service-chips="serviceChips"
                :now-ms="nowMs"
                :selectable-hosts="selectableHosts ?? []"
                :hosts-up="hostsUp"
                @select-host="emit('select-host', $event)"
              >
                <template #aggregation>
                  <DetailAggregationSection
                    v-if="aggregationSummary"
                    :summary="aggregationSummary"
                    :chips="activeChips"
                    :view="aggregationView"
                    :view-options="aggregationViewOptions"
                    :can-switch-view="(object.expand_depth ?? 0) > 0"
                    :rows="aggregationListRows"
                    :multi-host="aggregationListMultiHost"
                    :problem-leaf-count="aggregationProblemLeaves.length"
                    :can-acknowledge="canCommand('acknowledge')"
                    :stale="state.stale === true"
                    @update:view="setAggregationView"
                    @pick-leaf="onAggregationLeafClick"
                    @bulk-acknowledge="onBulkAcknowledgeClick"
                  />
                </template>
              </DetailStatusTab>
            </CmkTabContent>

            <CmkTabContent v-if="tabShown.performance" id="performance" spacing="none">
              <DetailPerformanceTab
                :headline="mainHeadline"
                :headline-row="mainPerfRow"
                :history-data="historyData"
                :history-key="mainHistoryKey"
                :history-thresholds="mainThresholds"
                :history-window-secs="HISTORY_MINUTES * 60"
                :headline-unit="mainMetric?.unit"
                :long-output-rows="longOutputRows"
                :other-rows="otherPerfRows"
              />
            </CmkTabContent>

            <CmkTabContent v-if="tabShown.context" id="context" spacing="none">
              <DetailContextTab
                :details="details"
                :selectable-hosts="selectableHosts ?? []"
                @select-host="emit('select-host', $event)"
              />
            </CmkTabContent>

            <CmkTabContent v-if="tabShown.members" id="members" spacing="none">
              <DetailMembersTab
                :members="groupMembers"
                :visible-members="visibleMembers"
                :filtered-count="filteredMembers.length"
                :truncated-count="truncatedMemberCount"
                :truncated="membersTruncated"
                :total-count="memberCount"
                :loading="loadingMembers"
                :chips="memberChips"
                :search="memberSearch"
                :only-problems="onlyProblems"
                :now-ms="nowMs"
                :state-tone="memberStateTone"
                :state-badge="memberStateBadge"
                @update:search="memberSearch = $event"
                @update:only-problems="onlyProblems = $event"
                @select-member="onSelectMember"
              />
            </CmkTabContent>

            <CmkTabContent v-if="tabShown.activity" id="activity" spacing="none">
              <DetailActivityTab :details="details" :now-ms="nowMs" />
            </CmkTabContent>
          </template>
        </CmkTabs>
      </div>

      <!-- An aggregation gets no command footer: the commands dispatch by host
           and service, which a BI aggregation does not have. Its own pane offers
           the one command that does apply -- acknowledging the real leaves
           underneath. -->
      <DetailActions
        v-if="actions.scope.value"
        v-model:feedback-open="actions.feedbackOpen.value"
        :state="state"
        :problematic="isProblemState(state?.state)"
        :is-group="actions.scope.value === 'group'"
        :member-count="memberCount"
        :can="canCommand"
        :running="actions.running"
        :feedback="actions.feedback.value"
        @select="actions.select"
      />

      <footer v-else-if="isSite && siteProblemsUrl" class="maps-detail-drawer__site-actions">
        <CmkButton
          variant="success"
          :href="siteProblemsUrl"
          target="_blank"
          rel="noopener noreferrer"
        >
          {{ _t('Show problems') }}
        </CmkButton>
      </footer>
    </aside>
  </Transition>

  <ObjectActionModal
    v-if="object && actions.activeAction.value"
    :object="object"
    :action="actions.activeAction.value"
    :submit="actions.submit"
    @close="actions.close"
  />
  <MapsConfirmDialog
    :open="actions.confirmingRemoveDowntimes.value"
    variant="warning"
    :title="_t('Remove all downtimes of %{name}?', { name: displayName })"
    :confirm-label="_t('Remove downtimes')"
    @confirm="actions.confirmRemoveDowntimes"
    @cancel="actions.close"
  />
</template>

<style scoped>
.maps-detail-drawer {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;

  /* Above everything drawn on the map, Leaflet's own controls included. */
  z-index: var(--z-index-modal);
  display: flex;
  flex-direction: column;
  width: min(400px, 100%);
  box-sizing: border-box;
  border-left: 4px solid var(--default-border-color-green);
  background: var(--default-bg-color);

  &:focus {
    outline: none;
  }
}

.maps-detail-drawer__slide-enter-active,
.maps-detail-drawer__slide-leave-active {
  transition:
    opacity 0.2s ease-in-out,
    transform 0.2s ease-in-out;
}

.maps-detail-drawer__slide-enter-from,
.maps-detail-drawer__slide-leave-to {
  opacity: 0;
  transform: translateX(50%);
}

/* The state, said once more in colour alone: readable from across the room,
   which is how a drawer left open on a wall display gets read. */
.maps-detail-drawer__severity-bar {
  height: 3px;
  flex-shrink: 0;
  background: var(--maps-detail-drawer-accent);
}

.maps-detail-drawer__body {
  flex: 1 1 auto;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.maps-detail-drawer__tabs {
  flex: 1 1 auto;
  min-height: 0;
}

.maps-detail-drawer__tab-with-count {
  display: inline-flex;
  align-items: center;
  gap: var(--dimension-3);
}

.maps-detail-drawer__tab-count {
  background: color-mix(in srgb, var(--color-state-warning) 20%, transparent);
  color: var(--font-color);
  font-size: var(--font-size-small);
  line-height: 14px;
  min-width: 16px;
  padding: 0 var(--dimension-3);
  border-radius: 999px;
  text-align: center;
  font-weight: var(--font-weight-bold);
}

.maps-detail-drawer__site-actions {
  border-top: 1px solid var(--default-border-color);
  padding: var(--dimension-5) var(--dimension-6);
  flex-shrink: 0;
  background: var(--ux-theme-3);
}
</style>
