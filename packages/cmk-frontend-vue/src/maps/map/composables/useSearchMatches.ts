/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * The search terms a map cannot answer from what it holds -- labels, tags and
 * the groups its hosts and services are in -- asked of Livestatus once per
 * search, not on every state update. Livestatus answers with the caller's
 * permissions, among the hosts the map shows.
 */
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { useDebounceFn } from 'cmk-ui-library/lib/useDebounce'
import { type Ref, computed, readonly, shallowRef, watch } from 'vue'

import { useMapsApis, useToast } from '@/maps/services/context'
import type { SearchMatch, SearchTermRequest } from '@/maps/types/api'
import {
  type FilterField,
  type FilterTerm,
  type LivestatusMatcher
} from '@/maps/utils/objectFilter'
import { sameValues } from '@/maps/utils/stableRecords'

type SearchKind = SearchTermRequest['kind']

const DEBOUNCE_MS = 250

const SEARCH_KINDS: ReadonlySet<string> = new Set([
  'hostlabel',
  'servicelabel',
  'hosttag',
  'hostgroup',
  'servicegroup'
] satisfies SearchKind[])

function isSearchKind(field: FilterField): field is SearchKind {
  return SEARCH_KINDS.has(field)
}

function sameTerms(a: readonly SearchTermRequest[], b: readonly SearchTermRequest[]): boolean {
  return a.length === b.length && a.every((term, index) => sameValues(term, b[index]!))
}

const SERVICE_KINDS: ReadonlySet<SearchKind> = new Set(['servicelabel', 'servicegroup'])

interface Matched {
  hosts: ReadonlySet<string>
  /** The matched services by host, so a lookup builds no key. */
  services: ReadonlyMap<string, ReadonlySet<string>>
}

type Answers = ReadonlyMap<SearchKind, ReadonlyMap<string, Matched>>

const NO_ANSWERS: Answers = new Map()

// The most terms and hosts one request takes (``MapsSearchRequest``); a longer
// search is asked in parts.
const TERMS_PER_REQUEST = 5
const HOSTS_PER_REQUEST = 10000

function chunked<T>(items: readonly T[], size: number): T[][] {
  const chunks: T[][] = []
  for (let at = 0; at < items.length; at += size) {
    chunks.push(items.slice(at, at + size))
  }
  return chunks
}

function matchedOf(answers: readonly SearchMatch[]): Matched {
  const hosts = new Set<string>()
  const services = new Map<string, Set<string>>()
  for (const answer of answers) {
    answer.hosts.forEach((host) => hosts.add(host))
    for (const { host, service } of answer.services) {
      const ofHost = services.get(host) ?? new Set()
      ofHost.add(service)
      services.set(host, ofHost)
    }
  }
  return { hosts, services }
}

function sameHosts(previous: readonly string[], names: readonly string[]): boolean {
  if (previous.length !== names.length) {
    return false
  }
  const known = new Set(previous)
  return names.every((name) => known.has(name))
}

export interface SearchMatches {
  /** Whether Livestatus matched the host, or its service, for ``term``. */
  matches: LivestatusMatcher
  /** Changes with every answer, for a renderer that draws the matches itself. */
  answered: Readonly<Ref<unknown>>
}

export function useSearchMatches(source: {
  terms: () => FilterTerm[]
  /** The hosts the map shows, the only ones asked about. */
  hostNames: () => readonly string[]
}): SearchMatches {
  const { _t } = usei18n()
  const { objects } = useMapsApis()
  const toast = useToast()
  const answers = shallowRef<Answers>(NO_ANSWERS)

  // Kept while equal: a new array per keystroke or per state update would ask again.
  const asked = computed<readonly SearchTermRequest[]>((previous) => {
    const unique = new Map<string, SearchTermRequest>()
    for (const term of source.terms()) {
      if (isSearchKind(term.field)) {
        unique.set(`${term.field}\n${term.needle}`, { kind: term.field, value: term.needle })
      }
    }
    const terms = [...unique.values()]
    return previous && sameTerms(previous, terms) ? previous : terms
  })
  // Read only while a term is asked, and kept while the same hosts come in
  // another order: the states and the topology change on every update, the
  // host set rarely.
  const hostNames = computed<readonly string[]>((previous) => {
    const names = asked.value.length ? source.hostNames() : []
    return previous && sameHosts(previous, names) ? previous : names
  })

  let run = 0

  function forget(): void {
    if (answers.value !== NO_ANSWERS) {
      answers.value = NO_ANSWERS
    }
  }

  async function ask(): Promise<void> {
    const terms = asked.value
    const hosts = hostNames.value
    if (!terms.length || !hosts.length) {
      return
    }
    const current = ++run
    try {
      const termChunks = chunked(terms, TERMS_PER_REQUEST)
      const hostChunks = chunked(hosts, HOSTS_PER_REQUEST)
      const found = await Promise.all(
        termChunks.map((termChunk) =>
          Promise.all(hostChunks.map((hostChunk) => objects.searchMembers(termChunk, hostChunk)))
        )
      )
      if (current !== run) {
        return
      }
      const next = new Map<SearchKind, Map<string, Matched>>()
      termChunks.forEach((termChunk, chunk) => {
        termChunk.forEach((term, index) => {
          const byValue = next.get(term.kind) ?? new Map<string, Matched>()
          byValue.set(
            term.value,
            matchedOf((found[chunk] ?? []).flatMap((answer) => answer[index] ?? []))
          )
          next.set(term.kind, byValue)
        })
      })
      answers.value = next
    } catch (error: unknown) {
      if (current === run) {
        forget()
        toast.error(error instanceof Error ? untranslated(error.message) : _t('Search failed'))
      }
    }
  }

  const askSoon = useDebounceFn(() => void ask(), DEBOUNCE_MS)

  watch(
    [asked, hostNames],
    ([terms], previous) => {
      // Whatever is still underway answers a question no longer asked. Other
      // hosts keep the answer up until the new one is in, so the hits don't blink.
      run++
      if (terms !== previous?.[0]) {
        forget()
      }
      if (terms.length) {
        askSoon()
      }
    },
    { immediate: true }
  )

  return {
    answered: readonly(answers),
    matches: (term, host, service) => {
      const kind = term.field
      if (!isSearchKind(kind) || !host) {
        return false
      }
      const found = answers.value.get(kind)?.get(term.needle)
      if (!found) {
        return false
      }
      if (!SERVICE_KINDS.has(kind)) {
        return found.hosts.has(host)
      }
      return service ? (found.services.get(host)?.has(service) ?? false) : false
    }
  }
}
