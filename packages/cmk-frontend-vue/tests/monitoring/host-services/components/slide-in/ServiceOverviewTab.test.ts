/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'

import ServiceOverviewTab from '@/monitoring/host-services/components/slide-in/ServiceOverviewTab.vue'
import type { ServiceOverview } from '@/monitoring/shared/api/types'
import { MONITORING_SERVICE } from '@/monitoring/shared/components/MonitoringTableContext'
import { DEFAULT_DISPLAY_OPTIONS, type DisplayOptions } from '@/monitoring/shared/types'

import { makeListingService } from '../../../shared/services/testHelpers'

const DISPLAY_OPTIONS: DisplayOptions = { ...DEFAULT_DISPLAY_OPTIONS, timestampFormat: 'abs' }

const HOST_LINK = 'view.py?view_name=hoststatus&site=local&host=web-server-01'
const SERVICE_LINK = 'view.py?view_name=service&site=local&host=web-server-01&service=CPU+load'
const PARAMETERS_LINK = 'wato.py?mode=object_parameters&host=web-server-01&service=CPU+load'
const GRAPHS_LINK =
  'view.py?view_name=service_graphs&site=local&host=web-server-01&service=CPU+load'

function makeOverview(overrides: Partial<ServiceOverview> = {}): ServiceOverview {
  return {
    name: 'CPU load',
    host_name: 'web-server-01',
    site_id: 'local',
    state: 'OK',
    is_flapping: false,
    stale: false,
    modes: [],
    host_alias: 'Web Server',
    host_state: 'UP',
    host_modes: [],
    legacy_host_status_link: HOST_LINK,
    legacy_service_status_link: SERVICE_LINK,
    legacy_service_parameters_link: PARAMETERS_LINK,
    legacy_service_discovery_link: null,
    legacy_service_graphs_link: GRAPHS_LINK,
    contact_groups: ['all'],
    summary: 'OK - load average: 0.10, 0.05, 0.01',
    long_output: '',
    last_check: 1783942710,
    last_state_change: 1783942740,
    current_attempt: 1,
    max_check_attempts: 3,
    next_check: 1783942800,
    scheduled_by_relay: false,
    tags: {},
    labels: {},
    ...overrides
  }
}

describe('ServiceOverviewTab', () => {
  it('names the host the service belongs to, with its alias and state', () => {
    render(ServiceOverviewTab, { props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview() } })

    expect(screen.getByText('web-server-01')).toBeInTheDocument()
    expect(screen.getByText('Web Server')).toBeInTheDocument()
    expect(screen.getByText('UP')).toBeInTheDocument()
  })

  it('shows the contact groups responsible for the service', () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ contact_groups: ['linux-admins', 'on-call'] })
      }
    })

    expect(screen.getByText('linux-admins')).toBeInTheDocument()
    expect(screen.getByText('on-call')).toBeInTheDocument()
  })

  it('shows what the check reported and when', () => {
    render(ServiceOverviewTab, { props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview() } })

    expect(screen.getByText('OK - load average: 0.10, 0.05, 0.01')).toBeInTheDocument()
    expect(screen.getByText('1/3')).toBeInTheDocument()
  })

  it('shows the state markers of the summary as badges', () => {
    const { container } = render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ summary: 'load: 3.1(!), temp: 90(!!)' })
      }
    })

    expect(container.querySelector('.cmk-state-tag--warning')).toHaveTextContent('WA')
    expect(container.querySelector('.cmk-state-tag--critical')).toHaveTextContent('CR')
    expect(container.textContent).toContain('load: 3.1')
  })

  it('names the timestamps as ages even when they show a point in time', () => {
    render(ServiceOverviewTab, { props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview() } })

    expect(screen.getByText('Check age:')).toHaveAttribute('title', 'Age of the check')
    expect(screen.getByText('State age:')).toHaveAttribute('title', 'Age of the state')
  })

  it('dashes out the next check of a passive service', () => {
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ next_check: null }) }
    })

    expect(screen.getByText('–')).toBeInTheDocument()
  })

  it('names the relay as managing the next check of an active check it runs', () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ next_check: null, scheduled_by_relay: true })
      }
    })

    expect(screen.getByText('Managed by the relay')).toBeInTheDocument()
  })

  it('dashes out the state age of a service that has never been checked', () => {
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ last_state_change: null }) }
    })

    expect(screen.getByText('–')).toBeInTheDocument()
  })

  it('dashes out the last check of a service that has never been checked', () => {
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ last_check: null }) }
    })

    expect(screen.getByText('–')).toBeInTheDocument()
  })

  it('shows the long output without the panel having to be opened', () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ long_output: '15 min load: 0.01 (per core: 0.01)' })
      }
    })

    expect(screen.getByText('15 min load: 0.01 (per core: 0.01)')).toBeVisible()
  })

  it('collapses the long output when the panel is closed', async () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ long_output: '15 min load: 0.01 (per core: 0.01)' })
      }
    })

    await userEvent.click(screen.getByRole('button', { name: /Toggle Service details/ }))

    expect(screen.getByText('15 min load: 0.01 (per core: 0.01)')).not.toBeVisible()
  })

  it('shows the state markers of the long output as badges', () => {
    const { container } = render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ long_output: 'Inodes used: 97%(!!)' })
      }
    })

    const details = container.querySelector('.monitoring-service-overview-tab__details-text')
    expect(details?.querySelector('.cmk-state-tag--critical')).toHaveTextContent('CR')
  })

  it('keeps the details panel when the plugin produced no output', () => {
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ long_output: '' }) }
    })

    expect(screen.getByText('This check plugin reports no further details.')).toBeVisible()
  })

  it('shows the service tags, ordered the way the table orders them', () => {
    const { container } = render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ tags: { networking: 'lan', criticality: 'prod' } })
      }
    })

    expect(screen.getByText('criticality: prod')).toBeInTheDocument()
    expect(screen.getByText('networking: lan')).toBeInTheDocument()

    const chips = Array.from(container.querySelectorAll('.monitoring-overview-chips .cmk-tag')).map(
      (chip) => chip.textContent?.trim()
    )
    expect(chips.indexOf('criticality: prod')).toBeLessThan(chips.indexOf('networking: lan'))
  })

  it('shows the service labels with their value', () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({
          labels: { 'cmk/check_plugin': { value: 'cpu_load', source: 'discovered' } }
        })
      }
    })

    expect(screen.getByText(/cmk\/check_plugin:/)).toHaveTextContent('cmk/check_plugin: cpu_load')
  })

  it('keeps the tag and label rows when the service has neither', () => {
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ tags: {}, labels: {} }) }
    })

    expect(screen.getByText('Tags:')).toBeInTheDocument()
    expect(screen.getByText('Labels:')).toBeInTheDocument()
  })

  it('links to the host details from the host row', () => {
    render(ServiceOverviewTab, { props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview() } })

    expect(screen.getByRole('link', { name: 'Show host state' })).toHaveAttribute('href', HOST_LINK)
  })

  it('shows the modes of the host next to its state', () => {
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({
          host_modes: [
            {
              id: 'downtime',
              icon_name: 'downtime',
              link: 'view.py?view_name=downtimes_of_host&site=local&host=web-server-01',
              title: 'Host is in scheduled downtime'
            }
          ]
        })
      }
    })

    expect(screen.getByRole('link', { name: 'Host is in scheduled downtime' })).toBeInTheDocument()
  })

  it('narrows the listing to the services carrying a tag clicked on', async () => {
    const service = makeListingService()
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ tags: { criticality: 'prod' } })
      },
      global: { provide: { [MONITORING_SERVICE as symbol]: service } }
    })

    await userEvent.click(screen.getByRole('button', { name: 'criticality: prod' }))

    expect(service.filterState.value).toStrictEqual({
      type: 'condition',
      field: 'tags',
      op: 'all_of',
      value: ['criticality:prod']
    })
  })

  it('narrows the listing to the services assigned to a contact group clicked on', async () => {
    const service = makeListingService()
    render(ServiceOverviewTab, {
      props: { displayOptions: DISPLAY_OPTIONS, data: makeOverview({ contact_groups: ['linux'] }) },
      global: { provide: { [MONITORING_SERVICE as symbol]: service } }
    })

    await userEvent.click(screen.getByRole('button', { name: 'linux' }))

    expect(service.filterState.value).toStrictEqual({
      type: 'condition',
      field: 'contact_groups',
      op: 'one_of',
      value: ['linux']
    })
  })

  it('narrows the listing to the services carrying a label clicked on', async () => {
    const service = makeListingService()
    render(ServiceOverviewTab, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        data: makeOverview({ labels: { owner: { value: 'platform', source: 'explicit' } } })
      },
      global: { provide: { [MONITORING_SERVICE as symbol]: service } }
    })

    await userEvent.click(screen.getByRole('button', { name: 'owner: platform' }))

    expect(service.filterState.value).toStrictEqual({
      type: 'condition',
      field: 'labels',
      op: 'all_of',
      value: ['owner:platform']
    })
  })
})
