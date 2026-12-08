/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, ref, watch } from 'vue'

import type { MapStateCount } from '@/maps/map/components/MapStateCounts.vue'
import { useMapsApis } from '@/maps/services/context'
import type { GroupMember, MapElement, ObjectState } from '@/maps/types/api'
import { countsServicesByFilter } from '@/maps/utils/mapNavigation'
import { newObjectState } from '@/maps/utils/model'
import { isProblemState } from '@/maps/utils/problemState'
import { stateRank } from '@/maps/utils/stateColors'
import { hostStateCounts, serviceStateCounts, summaryStateCounts } from '@/maps/utils/stateCounts'

interface GroupMembersOptions {
  object: () => MapElement | null
  connectionId: () => string | null | undefined
  /** The map the object is on, whose daemon knows the hosts a geo map bundle covers. */
  mapName: () => string | null | undefined
  /** The object's state, whose counts cover the members a long list leaves out. */
  state: () => ObjectState | undefined
}

const MEMBER_TRUNCATE = 50

/**
 * The state a member opens with in the drawer. A member is rarely on the map,
 * so it has no streamed state; without its row's, the drawer would offer no
 * acknowledgement and show no status.
 */
export function memberState(member: GroupMember): ObjectState {
  return newObjectState({
    object_id: '',
    type: member.service ? 'service' : 'host',
    state: member.state,
    output: member.output,
    acknowledged: member.acknowledged,
    in_downtime: member.in_downtime,
    notifications_enabled: member.notifications_enabled,
    last_state_change: member.last_state_change
  })
}

/**
 * Member list for the drawer's Members tab: fetches per-member state for a
 * host-/service-group or dyngroup so the operator can triage without leaving
 * the drawer, and derives the health counts, search/problem filter, sorted +
 * truncated view, and the summary chips.
 */
export function useGroupMembers(options: GroupMembersOptions) {
  const { object, connectionId, mapName, state } = options
  const { objects, mapStates } = useMapsApis()
  const { _t } = usei18n()

  const groupMembers = ref<GroupMember[]>([])
  // A location bundle can cover more hosts than one lookup lists.
  const unlistedMembers = ref(0)
  // The GUI lists a group up to the rows of a view, problems first.
  const membersTruncated = ref(false)
  const loadingMembers = ref(false)
  const memberSearch = ref('')
  const onlyProblems = ref(false)

  // A geo map bundle is bound by its hosts, not by a filter.
  const bundleKind = () => {
    const current = object()
    return current?.type === 'dyngroup' ? current.bundle_kind : undefined
  }

  watch(
    [
      () => object()?.type,
      () => object()?.group_name,
      () => object()?.object_filter,
      () => object()?.object_types,
      () => object()?.exclude_members,
      bundleKind,
      () => object()?.bundle_hosts,
      () => object()?.id,
      mapName,
      connectionId
    ],
    async ([
      objType,
      groupName,
      objFilter,
      objTypes,
      excluded,
      kind,
      stored,
      objectId,
      map,
      connId
    ]) => {
      groupMembers.value = []
      unlistedMembers.value = 0
      membersTruncated.value = false
      memberSearch.value = ''
      onlyProblems.value = false
      if (!connId) {
        return
      }
      const isHostOrServiceGroup = objType === 'hostgroup' || objType === 'servicegroup'
      if (isHostOrServiceGroup && !groupName) {
        return
      }
      if (!isHostOrServiceGroup && objType !== 'dyngroup') {
        return
      }
      if (objType === 'dyngroup' && !kind && !objFilter) {
        return
      }
      if (kind === 'static' && !stored?.length) {
        return
      }
      if (kind === 'location' && !(map && objectId)) {
        return
      }
      loadingMembers.value = true
      try {
        let rows: GroupMember[]
        let unlisted = 0
        let truncated = false
        if (kind === 'location' && map && objectId) {
          // Hosts at its coordinate join it after it was saved; only the daemon resolves them.
          const covered = await mapStates.fetchBundleMembers(map, objectId)
          rows = await objects.fetchHostMembers(covered.hosts)
          unlisted = covered.total - covered.hosts.length
        } else if (kind) {
          rows = await objects.fetchHostMembers(stored ?? [])
        } else if (objType === 'dyngroup') {
          const found = await objects.fetchDyngroupMembers(objTypes ?? 'host', objFilter ?? '')
          rows = found.members
          truncated = found.truncated
        } else if (objType === 'hostgroup' || objType === 'servicegroup') {
          const found = await objects.fetchGroupMembers(objType, groupName ?? '', excluded || null)
          rows = found.members
          truncated = found.truncated
        } else {
          return
        }
        // Stale-response guard.
        if (
          object()?.type === objType &&
          object()?.group_name === groupName &&
          object()?.object_filter === objFilter &&
          object()?.object_types === objTypes &&
          bundleKind() === kind &&
          object()?.bundle_hosts === stored &&
          object()?.id === objectId &&
          mapName() === map &&
          object()?.exclude_members === excluded
        ) {
          groupMembers.value = rows
          unlistedMembers.value = unlisted
          membersTruncated.value = truncated
        }
      } catch {
        groupMembers.value = []
      } finally {
        loadingMembers.value = false
      }
    },
    { immediate: true }
  )

  const filteredMembers = computed(() => {
    const needle = memberSearch.value.trim().toLowerCase()
    return groupMembers.value
      .filter((m) => {
        if (onlyProblems.value && !isProblemState(m.state)) {
          return false
        }
        if (!needle) {
          return true
        }
        return (
          m.host.toLowerCase().includes(needle) ||
          m.service.toLowerCase().includes(needle) ||
          m.output.toLowerCase().includes(needle)
        )
      })
      .sort(
        (a, b) =>
          stateRank(b.state) - stateRank(a.state) ||
          a.host.localeCompare(b.host) ||
          a.service.localeCompare(b.service)
      )
  })

  const visibleMembers = computed(() => filteredMembers.value.slice(0, MEMBER_TRUNCATE))
  // The unlisted ones were never fetched, so a search or the problem filter cannot speak for them.
  const truncatedMemberCount = computed(
    () =>
      Math.max(0, filteredMembers.value.length - MEMBER_TRUNCATE) +
      (memberSearch.value.trim() || onlyProblems.value ? 0 : unlistedMembers.value)
  )
  // A group of hosts counts hosts; a dynamic group what it is made of.
  const countsHosts = computed(() => {
    const current = object()
    return (
      current?.type === 'hostgroup' ||
      (current?.type === 'dyngroup' && !countsServicesByFilter(current))
    )
  })
  const summary = computed(() => {
    const current = state()
    return countsHosts.value ? current?.hosts_summary : current?.services_summary
  })
  const summaryTotal = computed(() =>
    summary.value
      ? (summary.value.ok ?? 0) +
        (summary.value.warning ?? 0) +
        (summary.value.critical ?? 0) +
        (summary.value.unknown ?? 0) +
        (summary.value.pending ?? 0)
      : null
  )

  // A long list does not know how many members it leaves out until the state counts them.
  const memberCount = computed<number | null>(() =>
    membersTruncated.value ? summaryTotal.value : groupMembers.value.length + unlistedMembers.value
  )

  const isGroup = computed(() => {
    const t = object()?.type
    return t === 'hostgroup' || t === 'servicegroup' || t === 'dyngroup'
  })

  // A host group's members are hosts and are counted as such.
  const memberChips = computed<MapStateCount[]>(() => {
    if (membersTruncated.value) {
      return summary.value
        ? summaryStateCounts(_t, summary.value, countsHosts.value ? 'hosts' : 'services')
        : []
    }
    const counts: Record<string, number> = {}
    for (const member of groupMembers.value) {
      counts[member.state] = (counts[member.state] ?? 0) + 1
    }
    return groupMembers.value.every((member) => !member.service)
      ? hostStateCounts(_t, counts)
      : serviceStateCounts(_t, counts)
  })

  function memberStateTone(state: string): string {
    if (state === 'CRITICAL' || state === 'DOWN') {
      return 'crit'
    }
    if (state === 'WARNING') {
      return 'warn'
    }
    if (state === 'UNKNOWN' || state === 'UNREACHABLE') {
      return 'unknown'
    }
    if (state === 'PENDING') {
      return 'pending'
    }
    return 'ok'
  }

  function memberStateBadge(state: string): string {
    switch (state) {
      case 'CRITICAL':
      case 'DOWN':
        return state === 'DOWN' ? 'D' : 'C'
      case 'WARNING':
        return 'W'
      case 'UNKNOWN':
        return '?'
      case 'UNREACHABLE':
        return 'U'
      case 'PENDING':
        return '·'
      case 'OK':
      case 'UP':
        return '✓'
      default:
        return '·'
    }
  }

  return {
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
  }
}
