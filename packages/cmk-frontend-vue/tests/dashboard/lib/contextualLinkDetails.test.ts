/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { contextualLinkDetails } from '@/dashboard/lib/contextualLinkDetails'
import { type ContextualLinkEntry, plainLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

const ENTRY: ContextualLinkEntry = {
  ...plainLinkEntry('All hosts', 'view.py?view_name=allhosts'),
  showsFiltersAndTimeRange: true
}

const TITLES: Record<string, string> = { host: 'Host name', siteopt: 'Site' }

function filterTitle(filterId: string): string {
  return TITLES[filterId] ?? filterId
}

describe('contextualLinkDetails', () => {
  it('says nothing for a link that passes nothing on', () => {
    expect(contextualLinkDetails(ENTRY, filterTitle)).toEqual([])
  })

  it('names the filters of the clicked element by their titles', () => {
    const entry = { ...ENTRY, filterIds: ['siteopt', 'host'] }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual([
      'With filters from this item: Site, Host name'
    ])
  })

  it('shows two filters and counts the others', () => {
    const entry = { ...ENTRY, filterIds: ['siteopt', 'host', 'hostgroup', 'host_labels'] }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual([
      'With filters from this item: Site, Host name, +2'
    ])
  })

  it('counts the dashboard & widget filters and names the rolling time range', () => {
    const entry = {
      ...ENTRY,
      contextFilterCount: 4,
      timeRange: { from: 'now-14400s', to: 'now' }
    }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual([
      '4 dashboard & widget filters · Last 4 hours'
    ])
  })

  it('adds the dashboard & widget filters to the filters of the clicked element', () => {
    const entry = { ...ENTRY, filterIds: ['host'], contextFilterCount: 1 }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual([
      'With filters from this item: Host name',
      'Plus 1 dashboard & widget filter'
    ])
  })

  it('names a rolling time range under a minute in seconds', () => {
    const entry = { ...ENTRY, timeRange: { from: 'now-20s', to: 'now' } }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual(['Last 20 seconds'])
  })

  it('names a rolling time range of whole days in days', () => {
    const entry = { ...ENTRY, timeRange: { from: 'now-172800s', to: 'now' } }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual(['Last 2 days'])
  })

  it('names a rolling time range of part hours in minutes', () => {
    const entry = { ...ENTRY, timeRange: { from: 'now-5400s', to: 'now' } }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual(['Last 90 minutes'])
  })

  it('names a fixed time range only as a time range', () => {
    const entry = { ...ENTRY, timeRange: { from: '1000000', to: '2000000' } }

    expect(contextualLinkDetails(entry, filterTitle)).toEqual(['Time range'])
  })
})
