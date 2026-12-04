/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import type { ExplainThisIssueData } from 'cmk-shared-typing/typescript/ai_button'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import client from 'cmk-ui-library/lib/rest-api-client/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ServiceSlideIn, {
  SERVICE_GRAPHS_TAB_ID
} from '@/monitoring/host-services/components/ServiceSlideIn.vue'
import type {
  HostRef,
  HostServiceEntry,
  ServiceOverview,
  ServiceRef
} from '@/monitoring/shared/api/types'
import { MONITORING_SERVICE } from '@/monitoring/shared/components/MonitoringTableContext'
import { ACK_ACTION_ID } from '@/monitoring/shared/components/action/actions/acknowledge'
import { RESCHEDULE_ACTION_ID } from '@/monitoring/shared/components/action/actions/reschedule'
import type { MonitoringActionRegistry } from '@/monitoring/shared/components/action/registry'
import type { ActionOutcome } from '@/monitoring/shared/components/action/types'
import type { CellAction } from '@/monitoring/shared/components/cell/ActionsCell.vue'
import { ACTION_REFRESH_DELAY_MS } from '@/monitoring/shared/constants'
import { DEFAULT_DISPLAY_OPTIONS, type DisplayOptions } from '@/monitoring/shared/types'

import { makeListingService } from '../../shared/services/testHelpers'

const DISPLAY_OPTIONS: DisplayOptions = { ...DEFAULT_DISPLAY_OPTIONS, timestampFormat: 'abs' }

const HOST: HostRef = { site_id: 'local', name: 'web-server-01' }

const PERMITTED_ACTIONS: CellAction[] = [
  { id: ACK_ACTION_ID, label: 'Acknowledge problem' as TranslatedString, icon: 'ack' },
  { id: RESCHEDULE_ACTION_ID, label: 'Reschedule check' as TranslatedString, icon: 'reload' }
]

const SUCCESS: ActionOutcome = { variant: 'success', message: 'Done' as TranslatedString }

function makeActionRegistry(
  perform: (targets: ServiceRef[]) => Promise<ActionOutcome> = async () => SUCCESS
): MonitoringActionRegistry<ServiceRef> {
  const action = (id: string, title: string) => ({
    id,
    title: title as TranslatedString,
    submitLabel: title as TranslatedString,
    defaultValues: () => ({}),
    perform: (targets: ServiceRef[]) => perform(targets)
  })
  return {
    [ACK_ACTION_ID]: action(ACK_ACTION_ID, 'Acknowledge problem'),
    [RESCHEDULE_ACTION_ID]: action(RESCHEDULE_ACTION_ID, 'Reschedule check')
  }
}

function makeService(overrides: Partial<HostServiceEntry> = {}): HostServiceEntry {
  return {
    name: 'CPU load',
    state: 'OK',
    is_flapping: false,
    stale: false,
    summary: 'OK - load average: 0.10, 0.05, 0.01',
    last_check: 1783942710,
    last_state_change: 1783942740,
    reschedule: {
      label: 'Reschedule check',
      tooltip: 'Reschedule check',
      icon_name: 'reload',
      target: 'CPU load'
    },
    ...overrides
  }
}

function makeOverview(overrides: Partial<ServiceOverview> = {}): ServiceOverview {
  return {
    name: 'CPU load',
    host_name: HOST.name,
    site_id: HOST.site_id,
    state: 'OK',
    is_flapping: false,
    stale: false,
    modes: [],
    host_alias: 'Web Server',
    host_state: 'UP',
    host_modes: [],
    legacy_host_status_link: 'view.py?view_name=hoststatus&site=local&host=web-server-01',
    legacy_service_status_link:
      'view.py?view_name=service&site=local&host=web-server-01&service=CPU+load',
    legacy_service_parameters_link:
      'wato.py?mode=object_parameters&host=web-server-01&service=CPU+load',
    legacy_service_discovery_link: null,
    legacy_service_graphs_link:
      'view.py?view_name=service_graphs&site=local&host=web-server-01&service=CPU+load',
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

describe('ServiceSlideIn', () => {
  beforeEach(() => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview(),
      error: undefined,
      response: new Response()
    } as never)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('stays closed while no service is selected', () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: null, host: HOST }
    })

    expect(screen.queryByText('Service details')).not.toBeInTheDocument()
  })

  it('shows the overview of the selected service once it is loaded', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    expect(await screen.findByText('Service details')).toBeInTheDocument()
    expect(await screen.findByText('CPU load')).toBeInTheDocument()
  })

  it('requests the overview for the selected service of this host', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService({ name: 'Memory' }),
        host: HOST
      }
    })

    await screen.findByText('Service details')

    expect(client.GET).toHaveBeenCalledWith('/monitor/hosts/{hostname}/service', {
      params: {
        path: { hostname: 'web-server-01' },
        query: { site_id: 'local', service_name: 'Memory' }
      }
    })
  })

  it('reloads the overview when another service is picked while the panel is open', async () => {
    const { rerender } = render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    await rerender({ service: makeService({ name: 'Memory' }), host: HOST })

    expect(client.GET).toHaveBeenLastCalledWith('/monitor/hosts/{hostname}/service', {
      params: {
        path: { hostname: 'web-server-01' },
        query: { site_id: 'local', service_name: 'Memory' }
      }
    })
  })

  it('shows the mode icons in the header once the overview has loaded', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({
        modes: [
          {
            id: 'acknowledged',
            icon_name: 'ack',
            link: 'view.py?view_name=service&site=local&host=web-server-01&service=CPU+load',
            title: 'Problem acknowledged'
          }
        ]
      }),
      error: undefined,
      response: new Response()
    } as never)
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    expect(await screen.findByRole('link', { name: 'Problem acknowledged' })).toBeInTheDocument()
  })

  it('lets a stale overview lose the race against the service now on screen', async () => {
    let resolveStale: () => void = () => {}
    const stale = new Promise((resolve) => {
      resolveStale = () =>
        resolve({
          data: makeOverview({
            modes: [
              {
                id: 'acknowledged',
                icon_name: 'ack',
                link: 'view.py?view_name=service&site=local&host=web-server-01&service=CPU+load',
                title: 'Problem acknowledged'
              }
            ]
          }),
          error: undefined,
          response: new Response()
        })
    })
    vi.spyOn(client, 'GET')
      .mockReturnValueOnce(stale as never)
      .mockResolvedValue({
        data: makeOverview({ name: 'Memory' }),
        error: undefined,
        response: new Response()
      } as never)

    const { rerender } = render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    // The tab body loads once it is mounted, so there is a request to go stale
    // only after the panel is on screen.
    await vi.waitFor(() => expect(client.GET).toHaveBeenCalledTimes(1))
    await rerender({ service: makeService({ name: 'Memory' }), host: HOST })

    resolveStale()
    // Let every pending microtask run, so the stale response really does get its chance to win.
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(screen.queryByRole('link', { name: 'Problem acknowledged' })).not.toBeInTheDocument()
  })

  it('refreshes the header mode icons a moment after an action succeeds', async () => {
    vi.useFakeTimers()
    const user = userEvent.setup({ advanceTimers: (ms: number) => vi.advanceTimersByTime(ms) })
    vi.spyOn(client, 'GET')
      .mockResolvedValueOnce({
        data: makeOverview({ modes: [] }),
        error: undefined,
        response: new Response()
      } as never)
      .mockResolvedValue({
        data: makeOverview({
          modes: [
            {
              id: 'downtime',
              icon_name: 'downtime',
              link: 'view.py?view_name=downtimes_of_host&site=local&host=web-server-01',
              title: 'In scheduled downtime'
            }
          ]
        }),
        error: undefined,
        response: new Response()
      } as never)

    render(ServiceSlideIn, {
      props: {
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: PERMITTED_ACTIONS,
        displayOptions: DISPLAY_OPTIONS
      }
    })
    await vi.advanceTimersByTimeAsync(0)
    expect(screen.queryByRole('link', { name: 'In scheduled downtime' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Reschedule check' }))
    // The core applies external commands like a scheduled downtime asynchronously, so the
    // reload is delayed rather than immediate, giving it a moment to catch up.
    await vi.advanceTimersByTimeAsync(0)
    expect(client.GET).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(ACTION_REFRESH_DELAY_MS)

    expect(screen.getByRole('link', { name: 'In scheduled downtime' })).toBeInTheDocument()
    // Exactly one more request than the initial load: the Overview tab's own reload (driven by
    // reloadToken) already refreshes the header, so the direct call for the header must not
    // repeat it.
    expect(client.GET).toHaveBeenCalledTimes(2)
  })

  it('still refreshes the header when a tab other than Overview is shown', async () => {
    vi.useFakeTimers()
    const user = userEvent.setup({ advanceTimers: (ms: number) => vi.advanceTimersByTime(ms) })
    vi.spyOn(client, 'GET').mockImplementation(async (path) => {
      if (path === '/monitor/hosts/{hostname}/events') {
        return {
          data: {
            events: [],
            meta: {
              limit: 500,
              truncated: false,
              since: 0,
              time_window_days: 8,
              legacy_events_link: 'view.py?view_name=service_events'
            }
          },
          error: undefined,
          response: new Response()
        } as never
      }
      return {
        data: makeOverview({
          modes: [
            {
              id: 'downtime',
              icon_name: 'downtime',
              link: 'view.py?view_name=downtimes_of_host&site=local&host=web-server-01',
              title: 'In scheduled downtime'
            }
          ]
        }),
        error: undefined,
        response: new Response()
      } as never
    })

    render(ServiceSlideIn, {
      props: {
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: PERMITTED_ACTIONS,
        activeTabId: 'history',
        displayOptions: DISPLAY_OPTIONS
      }
    })
    await vi.advanceTimersByTimeAsync(0)
    expect(screen.queryByRole('link', { name: 'In scheduled downtime' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Reschedule check' }))
    await vi.advanceTimersByTimeAsync(ACTION_REFRESH_DELAY_MS)

    expect(screen.getByRole('link', { name: 'In scheduled downtime' })).toBeInTheDocument()
  })

  it('offers the service details and parameters as icon buttons in the header', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    expect(await screen.findByRole('link', { name: 'Show service details' })).toHaveAttribute(
      'href',
      'view.py?view_name=service&site=local&host=web-server-01&service=CPU+load'
    )
    expect(screen.getByRole('link', { name: 'Show service parameters' })).toHaveAttribute(
      'href',
      'wato.py?mode=object_parameters&host=web-server-01&service=CPU+load'
    )
  })

  it('offers the actions the user may run on the service', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: PERMITTED_ACTIONS
      }
    })

    expect(await screen.findByRole('button', { name: 'Acknowledge problem' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reschedule check' })).toBeInTheDocument()
  })

  it('shows no action buttons to a user who may run none of them', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry()
      }
    })
    await screen.findByText('Service details')

    expect(screen.queryByRole('button', { name: 'Acknowledge problem' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reschedule check' })).not.toBeInTheDocument()
  })

  it('leaves out a permitted action this page cannot perform', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: [
          ...PERMITTED_ACTIONS,
          {
            id: 'send_custom_notification',
            label: 'Send custom notification' as TranslatedString,
            icon: 'notifications'
          }
        ]
      }
    })

    await screen.findByRole('button', { name: 'Acknowledge problem' })

    expect(
      screen.queryByRole('button', { name: 'Send custom notification' })
    ).not.toBeInTheDocument()
  })

  it('performs a reschedule on the shown service right away', async () => {
    const performed: ServiceRef[][] = []
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(async (targets) => {
          performed.push(targets)
          return SUCCESS
        }),
        permittedActions: PERMITTED_ACTIONS
      }
    })

    await userEvent.click(await screen.findByRole('button', { name: 'Reschedule check' }))

    expect(performed).toEqual([[{ host: HOST, description: 'CPU load' }]])
    expect(await screen.findByText('Done')).toBeInTheDocument()
  })

  it('opens the form of an action that needs input instead of performing it', async () => {
    const performed: ServiceRef[][] = []
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        actions: makeActionRegistry(async (targets) => {
          performed.push(targets)
          return SUCCESS
        }),
        permittedActions: PERMITTED_ACTIONS
      }
    })

    await userEvent.click(await screen.findByRole('button', { name: 'Acknowledge problem' }))

    expect(performed).toEqual([])
    expect(
      await screen.findByRole('button', { name: 'Back to service detail view' })
    ).toBeInTheDocument()
  })

  it('hides the parameters button from users who may not see rulesets', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({ legacy_service_parameters_link: null }),
      error: undefined,
      response: new Response()
    } as never)
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    await screen.findByRole('link', { name: 'Show service details' })

    expect(screen.queryByRole('link', { name: 'Show service parameters' })).not.toBeInTheDocument()
  })

  it('offers the service discovery as a link next to the actions', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({
        name: 'Check_MK Discovery',
        legacy_service_discovery_link: 'wato.py?mode=inventory&host=web-server-01'
      }),
      error: undefined,
      response: new Response()
    } as never)
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    expect(await screen.findByRole('link', { name: 'Run service discovery' })).toHaveAttribute(
      'href',
      'wato.py?mode=inventory&host=web-server-01'
    )
  })

  it('offers the service discovery in the row of the AI explanation, first', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({
        name: 'Check_MK Discovery',
        legacy_service_discovery_link: 'wato.py?mode=inventory&host=web-server-01'
      }),
      error: undefined,
      response: new Response()
    } as never)
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        aiExplain: true
      }
    })

    const aiRow = (await screen.findByTestId('service-ai-explain-button')).parentElement!
    const discovery = await screen.findByRole('link', { name: 'Run service discovery' })

    expect(aiRow.contains(discovery)).toBe(true)
    expect(aiRow.firstElementChild!.contains(discovery)).toBe(true)
    expect(screen.getAllByRole('link', { name: 'Run service discovery' })).toHaveLength(1)
  })

  it('offers no service discovery without a link to it', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })

    await screen.findByRole('link', { name: 'Show service details' })

    expect(screen.queryByRole('link', { name: 'Run service discovery' })).not.toBeInTheDocument()
  })

  it('offers no AI explanation outside the cloud edition', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    expect(screen.queryByTestId('service-ai-explain-button')).not.toBeInTheDocument()
  })

  it('asks the AI app to explain the shown service', async () => {
    const explainRequests: ExplainThisIssueData[] = []
    const listener = (event: Event) => {
      explainRequests.push((event as CustomEvent<ExplainThisIssueData>).detail)
    }
    document.addEventListener('cmk-ai-explain-button', listener)
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        aiExplain: true
      }
    })

    await userEvent.click(await screen.findByTestId('service-ai-explain-button'))
    document.removeEventListener('cmk-ai-explain-button', listener)

    expect(explainRequests).toEqual([
      {
        host_name: 'web-server-01',
        service_name: 'CPU load',
        service_state: 'OK',
        host_state: 'Up',
        is_stale: false
      }
    ])
  })

  it('waits for the overview before offering the AI explanation', () => {
    vi.spyOn(client, 'GET').mockReturnValue(new Promise(() => {}) as never)
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        aiExplain: true
      }
    })

    expect(screen.queryByTestId('service-ai-explain-button')).not.toBeInTheDocument()
  })

  it('offers no action menu to a page that provides no loader for it', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('loads the action menu of the service on show, not before', async () => {
    const loadActionMenu = vi.fn(async () => [
      {
        id: 'logwatch',
        label: 'Open log file viewer' as TranslatedString,
        icon: 'services' as const,
        url: 'view.py?view_name=logwatch&host=web-server-01'
      }
    ])
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService({ name: 'Memory' }),
        host: HOST,
        loadActionMenu
      }
    })
    await screen.findByText('Service details')
    expect(loadActionMenu).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

    expect(loadActionMenu).toHaveBeenCalledWith('Memory')
    expect(await screen.findByRole('menuitem', { name: /Open log file viewer/ })).toHaveAttribute(
      'href',
      'view.py?view_name=logwatch&host=web-server-01'
    )
  })

  const LOGWATCH_MENU_ENTRY: CellAction = {
    id: 'logwatch',
    label: 'Open log file viewer' as TranslatedString,
    icon: 'services',
    url: 'view.py?view_name=logwatch&host=web-server-01',
    ident: 'logwatch'
  }

  const DISCOVERY_MENU_ENTRY: CellAction = {
    id: 'discovery',
    label: 'Run service discovery' as TranslatedString,
    icon: 'services',
    url: 'wato.py?folder=&host=web-server-01&mode=inventory',
    ident: 'wato'
  }

  it('leaves the discovery out of the action menu while it is offered as a button', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({
        name: 'Check_MK Discovery',
        legacy_service_discovery_link: 'wato.py?mode=inventory&host=web-server-01'
      }),
      error: undefined,
      response: new Response()
    } as never)
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        loadActionMenu: async () => [LOGWATCH_MENU_ENTRY, DISCOVERY_MENU_ENTRY]
      }
    })
    await screen.findByRole('link', { name: 'Run service discovery' })

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

    expect(
      await screen.findByRole('menuitem', { name: /Open log file viewer/ })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('menuitem', { name: /Run service discovery/ })
    ).not.toBeInTheDocument()
  })

  it('keeps the discovery in the action menu while no button offers it', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        loadActionMenu: async () => [DISCOVERY_MENU_ENTRY]
      }
    })
    await screen.findByRole('link', { name: 'Show service details' })

    await userEvent.click(screen.getByRole('button', { name: 'More actions' }))

    expect(
      await screen.findByRole('menuitem', { name: /Run service discovery/ })
    ).toBeInTheDocument()
  })

  it('offers a History tab next to Overview, with Overview still shown first', async () => {
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    const tabs = screen.getAllByRole('tab').map((tab) => tab.textContent?.trim())

    expect(tabs).toEqual(['Overview', 'History', 'Service graphs'])
    expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true')
  })

  it('opens on the graphs, for a reader who came from the Perf-O-Meter', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService(),
        host: HOST,
        activeTabId: SERVICE_GRAPHS_TAB_ID
      }
    })
    await screen.findByText('Service details')

    expect(screen.getByRole('tab', { name: 'Service graphs' })).toHaveAttribute(
      'aria-selected',
      'true'
    )
  })

  it('loads the history of that one service when its tab is activated', async () => {
    vi.spyOn(client, 'GET').mockImplementation(((url: string) =>
      Promise.resolve(
        url === '/monitor/hosts/{hostname}/events'
          ? {
              data: {
                events: [],
                meta: {
                  limit: 500,
                  truncated: false,
                  since: Math.floor(Date.now() / 1000) - 8 * 24 * 60 * 60,
                  time_window_days: 8,
                  legacy_events_link:
                    'view.py?view_name=svcevents&site=local&host=web-server-01&service=CPU+load'
                }
              },
              error: undefined,
              response: new Response()
            }
          : { data: makeOverview(), error: undefined, response: new Response() }
      )) as never)
    render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    await userEvent.click(screen.getByRole('tab', { name: 'History' }))

    expect(client.GET).toHaveBeenCalledWith('/monitor/hosts/{hostname}/events', {
      params: {
        path: { hostname: 'web-server-01' },
        query: { site_id: 'local', service_name: 'CPU load' }
      }
    })
    expect(await screen.findByText('No events in the last 8 days.')).toBeInTheDocument()
  })

  it('emits close when the close button is used', async () => {
    const { emitted } = render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST }
    })
    await screen.findByText('Service details')

    await userEvent.click(screen.getByRole('button', { name: 'Close' }))

    expect(emitted()['close']).toHaveLength(1)
  })

  it('emits close once a label narrowed the listing behind it', async () => {
    vi.spyOn(client, 'GET').mockResolvedValue({
      data: makeOverview({ labels: { owner: { value: 'platform', source: 'explicit' } } }),
      error: undefined,
      response: new Response()
    } as never)
    const { emitted } = render(ServiceSlideIn, {
      props: { displayOptions: DISPLAY_OPTIONS, service: makeService(), host: HOST },
      global: { provide: { [MONITORING_SERVICE as symbol]: makeListingService() } }
    })

    await userEvent.click(await screen.findByRole('button', { name: 'owner: platform' }))

    expect(emitted()['close']).toHaveLength(1)
  })

  it('reschedules the Check_MK service for a service that is a byproduct of it', async () => {
    const perform = vi.fn(async () => SUCCESS)
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService({
          name: 'Check_MK Agent',
          reschedule: {
            label: "Reschedule 'Check_MK' service",
            tooltip: "Reschedule 'Check_MK' service",
            icon_name: 'reload-cmk',
            target: 'Check_MK'
          }
        }),
        host: HOST,
        actions: makeActionRegistry(perform),
        permittedActions: PERMITTED_ACTIONS
      }
    })

    await userEvent.click(
      await screen.findByRole('button', { name: "Reschedule 'Check_MK' service" })
    )

    expect(perform).toHaveBeenCalledWith([{ host: HOST, description: 'Check_MK' }])
  })

  it('offers no reschedule button for a service that cannot be rescheduled', async () => {
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: makeService({
          reschedule: {
            label: 'Reschedule check',
            tooltip: 'This service is based on cached agent data and cannot be rescheduled.',
            icon_name: 'cannot-reschedule'
          }
        }),
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: PERMITTED_ACTIONS
      }
    })
    await screen.findByText('Service details')

    expect(screen.getByRole('button', { name: 'Acknowledge problem' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Reschedule/ })).not.toBeInTheDocument()
  })

  it('offers no reschedule button without a reschedule offer', async () => {
    const unoffered = makeService()
    delete unoffered.reschedule
    render(ServiceSlideIn, {
      props: {
        displayOptions: DISPLAY_OPTIONS,
        service: unoffered,
        host: HOST,
        actions: makeActionRegistry(),
        permittedActions: PERMITTED_ACTIONS
      }
    })
    await screen.findByText('Service details')

    expect(screen.queryByRole('button', { name: /Reschedule/ })).not.toBeInTheDocument()
  })
})
