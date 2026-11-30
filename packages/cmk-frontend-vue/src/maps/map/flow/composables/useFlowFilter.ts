/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Narrowing a flow map down to what the operator is looking for.
 *
 * Non-matching nodes are dimmed and desaturated rather than removed, and the
 * matches are raised above them. Removing them would change the graph, which
 * would restart the force simulation and rearrange the whole map on every
 * keystroke — the operator would lose the picture they were reading. Only a
 * hit folded away is worth that: the map then draws it, once typing pauses.
 */
import { select } from 'd3-selection'
import { type Ref, computed, shallowRef, watch } from 'vue'

import type { SearchMatches } from '@/maps/map/composables/useSearchMatches'
import { HEALTHY_HOST_STATES } from '@/maps/map/flow/geometry'
import { KIND_TRAITS, serviceNameOf, serviceNodeId } from '@/maps/map/flow/nodeIds'
import type { FLink, FNode } from '@/maps/map/flow/nodes'
import { flowClass } from '@/maps/map/flow/paint'
import type { TopologyNode } from '@/maps/types/api'
import {
  DIMMED_FILTER,
  DIMMED_OPACITY,
  type FilterField,
  matchesFilterTerms,
  parseFilterTerms
} from '@/maps/utils/objectFilter'

export const PATH_OPACITY = 0.6

interface FlowFilterOptions {
  svgEl: Readonly<Ref<SVGSVGElement | null>>
  /** What the operator typed into the map's search. */
  needle: () => string
  problemsOnly: () => boolean
  worstServiceState: (node: FNode) => string | null
  /** The hosts the search names, folded away or not. */
  found: () => ReadonlySet<string>
  /** What Livestatus matched for the group, label and tag terms of the search. */
  livestatus: SearchMatches
}

export function useFlowFilter(options: FlowFilterOptions) {
  const { svgEl, needle, problemsOnly, worstServiceState, found, livestatus } = options

  // Parsed once per keystroke rather than once per node: the match runs inside
  // three loops over every node the map draws.
  const terms = computed(() => parseFilterTerms(needle()))
  const isActive = computed(() => problemsOnly() || terms.value.length > 0)

  function hasProblem(node: FNode): boolean {
    if (KIND_TRAITS[node.nodeType].hostShaped) {
      return !HEALTHY_HOST_STATES.has(node.state) || worstServiceState(node) !== null
    }
    return node.state !== 'OK' && node.state !== 'PENDING'
  }

  function hostNameOf(node: FNode): string {
    return node.nodeType === 'service' || node.nodeType === 'more' ? (node.hostId ?? '') : node.id
  }

  function named(node: FNode): boolean {
    const service = node.nodeType === 'service' ? serviceNameOf(node.id) : null
    return matchesFilterTerms(
      terms.value,
      (field) => fieldValue(node, field),
      (term) => livestatus.matches(term, hostNameOf(node), service)
    )
  }

  function fieldValue(node: FNode, field: FilterField): string[] {
    const serviceName = node.nodeType === 'service' ? serviceNameOf(node.id) : ''
    const hostName = hostNameOf(node)
    switch (field) {
      case 'host':
        return [hostName, node.topo?.alias ?? node.parentTopo?.alias ?? '']
      case 'service':
        return [serviceName]
      case 'id':
        return [node.id]
      case 'any':
        return [
          node.id,
          hostName,
          serviceName,
          node.topo?.alias ?? '',
          node.parentTopo?.alias ?? ''
        ]
      case 'hostgroup':
      case 'servicegroup':
      case 'hostlabel':
      case 'servicelabel':
      case 'hosttag':
        return []
    }
  }

  function matches(node: FNode): boolean {
    if (problemsOnly() && !hasProblem(node)) {
      return false
    }
    // A group is what the operator sees of the hits folded into it.
    if (node.foldMembers && terms.value.length) {
      const hits = found()
      return node.foldMembers.some((host) => hits.has(host))
    }
    return named(node)
  }

  /**
   * The hosts the search names, itself or by one of its services, so a map that
   * folds hosts away can draw them.
   */
  function foundHosts(topology: readonly TopologyNode[]): Set<string> {
    if (!terms.value.length) {
      return new Set()
    }
    return new Set(
      topology
        .filter(
          (topo) =>
            named({
              id: topo.name,
              nodeType: 'host',
              state: topo.state,
              output: '',
              bfsLevel: 0,
              topo
            }) ||
            (topo.services ?? []).some((service) =>
              named({
                id: serviceNodeId(topo.name, service.name),
                nodeType: 'service',
                hostId: topo.name,
                state: service.state,
                output: '',
                bfsLevel: 0,
                parentTopo: topo
              })
            )
        )
        .map((topo) => topo.name)
    )
  }

  /**
   * The nodes the filter leaves undimmed, or null while it is off, which is
   * also whether the dimming is written into the DOM: an inactive filter
   * clears it once instead of on every render.
   */
  const undimmed = shallowRef<ReadonlySet<string> | null>(null)

  function apply(): void {
    if (!svgEl.value) {
      return
    }
    const area = select(svgEl.value)
    const nodes = `g.${flowClass.node}`
    const links = `path.${flowClass.link}`
    const clear = (): void => {
      if (undimmed.value === null) {
        return
      }
      undimmed.value = null
      area.selectAll(`${nodes}, ${links}`).attr('opacity', 1)
      area.selectAll(nodes).style('filter', null)
    }
    if (!isActive.value) {
      clear()
      return
    }
    // Matched once per node, not once per read: each match parses nothing but
    // it does allocate a string per field per term, and the three node
    // callbacks and the link callback below would each ask again.
    const matched = new Set<string>()
    const nodeSelection = area.selectAll<SVGGElement, FNode>(nodes)
    nodeSelection.each((node) => {
      if (matches(node)) {
        matched.add(node.id)
      }
    })
    // A search that names nothing would dim the whole map into the dark
    // canvas; the search field already says so.
    if (!matched.size && !problemsOnly()) {
      clear()
      return
    }
    const linkSelection = area.selectAll<SVGPathElement, FLink>(links)
    const shown = terms.value.length ? withPathsUp(matched, linkSelection.data()) : matched
    undimmed.value = shown
    // The path to a hit is read, but the hit is what was searched for.
    nodeSelection
      .attr('opacity', (node) =>
        matched.has(node.id) ? 1 : shown.has(node.id) ? PATH_OPACITY : DIMMED_OPACITY
      )
      .style('filter', (node) => (shown.has(node.id) ? null : DIMMED_FILTER))
      // Raising re-inserts a node, which would take keyboard focus off it.
      .filter(function (node) {
        return matched.has(node.id) && this !== document.activeElement
      })
      .raise()
    linkSelection.attr('opacity', (link) =>
      shown.has(link.source.id) && shown.has(link.target.id) ? 1 : DIMMED_OPACITY
    )
  }

  /**
   * The hits and what they hang from, up to their site: a host found is read
   * by where it sits, which a dimmed path would hide.
   */
  function withPathsUp(matched: ReadonlySet<string>, drawnLinks: FLink[]): Set<string> {
    const parentOf = new Map<string, string>()
    for (const link of drawnLinks) {
      // The tree's own parent, not a further one: the path is read as drawn.
      if (!link.isServiceLink && !link.furtherParent) {
        parentOf.set(link.target.id, link.source.id)
      }
    }
    const shown = new Set(matched)
    for (const id of matched) {
      let parent = parentOf.get(id)
      while (parent !== undefined && !shown.has(parent)) {
        shown.add(parent)
        parent = parentOf.get(parent)
      }
    }
    return shown
  }

  watch([terms, problemsOnly, livestatus.answered], () => apply())

  return { apply, foundHosts, undimmed }
}
