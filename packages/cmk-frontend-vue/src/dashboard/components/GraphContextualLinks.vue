<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkButton from 'cmk-ui-library/components/CmkButton/CmkButton.vue'
import CmkMultitoneIcon from 'cmk-ui-library/components/CmkIcon/CmkMultitoneIcon.vue'
import CmkMenu from 'cmk-ui-library/components/CmkMenu'
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { useInjectDashboardEditing } from '@/dashboard/composables/useDashboardEditing'
import { useInjectDrillDownSource } from '@/dashboard/composables/useDrillDownSource'
import { useFilterTitle } from '@/dashboard/lib/contextualLinkDetails'
import {
  drawnServices,
  graphLinkOffer,
  windowVariables
} from '@/dashboard/lib/graphContextualLinks'
import type {
  GraphLinkContent,
  GraphLinks,
  GraphService,
  VisualContext
} from '@/dashboard/types/widget'
import { dashboardAPI } from '@/dashboard/utils'
import type { Metric, RequestedTimeRange } from '@/graphing'
import { useTimeRangeVariables } from '@/graphing/GlobalTimePicker/timeRangeUrl'

import ContextualLinkChooser from './ContextualLinkChooser.vue'

const { _t } = usei18n()

const props = defineProps<{
  content: GraphLinkContent
  context: VisualContext
  /** The one service a graph is drawn for; null for a graph naming the service of each line. */
  singleService: GraphService | null
  metrics: Metric[]
  timeRange: RequestedTimeRange
  followsDashboard: boolean
  setShown: (shown: boolean) => void
  highlight: (metricNames: string[]) => void
}>()

const editing = useInjectDashboardEditing()
const drillDownSource = useInjectDrillDownSource()
const dashboardTimeRange = useTimeRangeVariables()
const filterTitle = useFilterTitle()

// A graph on the dashboard's range carries it as the dashboard does: rolling while live.
const linkTimeRange = computed(() =>
  props.followsDashboard && dashboardTimeRange.value !== null
    ? dashboardTimeRange.value
    : windowVariables(props.timeRange)
)

const services = computed(() =>
  props.singleService === null ? drawnServices(props.metrics) : [props.singleService]
)

const resolved = ref<GraphLinks | null>(null)

async function fetchLinks(): Promise<GraphLinks | null> {
  if (services.value.length === 0) {
    return null
  }
  try {
    const response = await dashboardAPI.computeGraphLinks({
      source: { type: 'explicit', content: props.content, context: props.context },
      services: services.value
    })
    return response.value
  } catch {
    // The graph shows without its links; it only offers no way on.
    return null
  }
}

// A refresh draws the same services again, so only a change asks anew.
const requestKey = computed(() =>
  JSON.stringify({ content: props.content, context: props.context, services: services.value })
)
// Latest-wins: discard the answers of superseded requests.
let requestCounter = 0
watch(
  requestKey,
  async () => {
    const counter = ++requestCounter
    const links = await fetchLinks()
    if (counter === requestCounter) {
      resolved.value = links
    }
  },
  { immediate: true }
)

const offer = computed(() =>
  resolved.value === null
    ? { type: 'none' as const }
    : graphLinkOffer(resolved.value, props.metrics, {
        context: props.context,
        drilledFrom: drillDownSource.value,
        timeRange: linkTimeRange.value,
        filterTitle
      })
)

watch(
  () => offer.value.type !== 'none',
  (shown) => props.setShown(shown),
  { immediate: true }
)
// The index, as the menu keys its rows by it: after a refresh the line is the one of the row
// still highlighted.
const highlightedIndex = ref<number | null>(null)
const highlightedMetricName = computed(() =>
  offer.value.type === 'menu' && highlightedIndex.value !== null
    ? (offer.value.items[highlightedIndex.value]?.metricName ?? null)
    : null
)
watch(highlightedMetricName, (name) => props.highlight(name === null ? [] : [name]))

onBeforeUnmount(() => {
  props.setShown(false)
  if (highlightedMetricName.value !== null) {
    props.highlight([])
  }
})

const menuLabel = _t('Contextual links')
</script>

<template>
  <!-- While the dashboard is edited, following a link would leave its changes. -->
  <CmkButton
    v-if="offer.type !== 'none' && editing"
    size="small"
    disabled
    :title="menuLabel"
    :aria-label="menuLabel"
  >
    <CmkMultitoneIcon name="chain" primary-color="font" size="small" aria-hidden="true" />
  </CmkButton>
  <CmkMenu
    v-else-if="offer.type === 'menu'"
    :items="offer.items"
    :label="menuLabel"
    :links-heading="_t('Open')"
    @highlight="highlightedIndex = $event"
  />
  <ContextualLinkChooser v-else-if="offer.type === 'links'" :entries="offer.entries">
    <CmkButton size="small" :title="menuLabel" :aria-label="menuLabel">
      <CmkMultitoneIcon name="chain" primary-color="font" size="small" aria-hidden="true" />
    </CmkButton>
  </ContextualLinkChooser>
</template>
