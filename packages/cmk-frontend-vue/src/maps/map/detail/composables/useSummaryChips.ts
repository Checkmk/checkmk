/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed } from 'vue'

import type { MapStateCount } from '@/maps/map/components/MapStateCounts.vue'
import type { MapElement, ObjectState } from '@/maps/types/api'
import { buildCountsViewUrl } from '@/maps/utils/mapNavigation'
import { summaryStateCounts } from '@/maps/utils/stateCounts'

interface SummaryChipsOptions {
  object: () => MapElement | null
  state: () => ObjectState | undefined
  checkmkUrl: () => string | null | undefined
  /** Member host names for a dyngroup, so its chips can deep-link by host_regex. */
  dyngroupHosts?: () => string[] | null
}

/**
 * State-count chip rows shown in the drawer header: per-service-state chips for
 * whatever counts services, and per-host-state chips for groups of hosts and
 * sites. Each chip links into the matching Checkmk view.
 */
export function useSummaryChips(options: SummaryChipsOptions) {
  const { object, state, checkmkUrl, dyngroupHosts } = options
  const { _t } = usei18n()

  function chipUrl(kind: 'hosts' | 'services'): (stateName: string) => string | null {
    return (stateName) => {
      const obj = object()
      return obj
        ? buildCountsViewUrl(checkmkUrl() ?? null, obj, kind, dyngroupHosts?.() ?? null, stateName)
        : null
    }
  }

  const serviceChips = computed<MapStateCount[]>(() => {
    const s = state()?.services_summary
    return s ? summaryStateCounts(_t, s, 'services', chipUrl('services')) : []
  })

  const hostChips = computed<MapStateCount[]>(() => {
    const s = state()?.hosts_summary
    return s ? summaryStateCounts(_t, s, 'hosts', chipUrl('hosts')) : []
  })

  return { serviceChips, hostChips }
}
