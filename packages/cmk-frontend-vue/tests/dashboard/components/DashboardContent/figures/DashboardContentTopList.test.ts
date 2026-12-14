/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor, within } from '@testing-library/vue'
import { restApiHttp } from 'cmk-ui-library/vitest.msw'
import {
  resizeObserverReporting,
  useFakeResizeObserver
} from 'cmk-ui-library/vitest.resize-observer'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref, shallowRef } from 'vue'

import DashboardContentTopList from '@/dashboard/components/DashboardContent/figures/DashboardContentTopList.vue'
import { useProvideDrillDownSource } from '@/dashboard/composables/useDrillDownSource'
import { useProvideIsPublicDashboard } from '@/dashboard/composables/useIsPublicDashboard'
import type { ComputedTopList, TopListContent, VisualContext } from '@/dashboard/types/widget'

import { useComputeWidgetEndpoint } from '@tests/dashboard/computeWidgetEndpoint'
import { makeContentProps } from '@tests/dashboard/contentProps'

function topList(overrides: Partial<ComputedTopList> = {}): ComputedTopList {
  return {
    links: [],
    full_metric_name: 'CPU load',
    configured_default_title: 'CPU load: Top 10',
    default_title: 'CPU load: Top 2',
    value_range: { min_value: 0, max_value: 20 },
    entries: [
      {
        site_id: 'heute',
        host_name: 'host-b',
        service_description: 'CPU load',
        metric: {
          value: 20,
          formatted: '20.00 %',
          value_text: '20.00',
          unit: '%',
          color: '#ff0000'
        },
        host_link_properties: { links: [] },
        service_link_properties: { links: [] },
        stale_age_seconds: null
      },
      {
        site_id: 'heute',
        host_name: 'host-a',
        service_description: 'CPU load',
        metric: {
          value: 5,
          formatted: '5.00 %',
          value_text: '5.00',
          unit: '%',
          color: '#00ff00'
        },
        host_link_properties: { links: [] },
        service_link_properties: { links: [] },
        stale_age_seconds: null
      }
    ],
    errors: [],
    ...overrides
  }
}

function props(
  content: Partial<TopListContent> = {},
  filters: VisualContext = {},
  title: string = 'Top list'
) {
  return makeContentProps(
    {
      type: 'top_list' as const,
      metric: 'load1',
      columns: { show_service_description: true, show_bar_visualization: true },
      display_range: 'automatic' as const,
      ranking_order: 'high' as const,
      limit_to: 10,
      contextual_link: { type: 'default' as const },
      ...content
    },
    {
      widget_id: 'w1',
      general_settings: {
        title: { text: title, render_mode: 'with_background' },
        render_background: true
      },
      effectiveTitle: 'Top 10: CPU load',
      effective_filter_context: { uses_infos: [], filters, restricted_to_single: [] }
    }
  )
}

const endpoint = useComputeWidgetEndpoint(
  restApiHttp.post,
  '/domain-types/dashboard/actions/compute-top-list/invoke',
  topList()
)
useFakeResizeObserver(resizeObserverReporting(400, 200))

afterEach(() => {
  vi.unstubAllGlobals()
})

async function renderWidget(
  content: Partial<TopListContent> = {},
  {
    isPublicDashboard = false,
    filters = {} as VisualContext,
    drillDownSource = null as string | null,
    title = 'Top list',
    effectiveTitle = 'Top 10: CPU load',
    onUpdateTitle = (_title: string | undefined) => {}
  } = {}
) {
  const componentProps = { ...props(content, filters, title), effectiveTitle, onUpdateTitle }
  const wrapper = defineComponent({
    setup() {
      if (isPublicDashboard) {
        useProvideIsPublicDashboard()
      }
      if (drillDownSource !== null) {
        useProvideDrillDownSource(ref(drillDownSource))
      }
      return () => h(DashboardContentTopList, componentProps)
    }
  })
  const rendered = render(wrapper)
  await waitFor(() => {
    expect(rendered.container.querySelector('.db-content-top-list__scroll')).not.toBeNull()
    expect(rendered.container.querySelector('[aria-busy="true"]')).toBeNull()
  })
  return rendered
}

function columnHeaders(): (string | null)[] {
  return [...document.querySelectorAll('th')].map((th) => th.textContent!.trim())
}

describe('DashboardContentTopList', () => {
  it('requests the explicit widget', async () => {
    await renderWidget()

    expect(endpoint.requests).toEqual([
      { source: { type: 'explicit', content: props().content, context: {} } }
    ])
  })

  it('renders host, service and the metric column', async () => {
    await renderWidget()
    expect(columnHeaders()).toEqual(['#', 'Host', 'Service', 'CPU load'])
  })

  it('numbers the entries by rank by default', async () => {
    const { container } = await renderWidget()
    const ranks = [...container.querySelectorAll('tbody tr')].map((tr) =>
      tr.querySelector('td')!.textContent!.trim()
    )
    expect(ranks).toEqual(['1', '2'])
  })

  it('omits the rank column when the setting is disabled', async () => {
    await renderWidget({
      columns: {
        show_service_description: true,
        show_bar_visualization: true,
        show_rank_numbers: false
      }
    })
    expect(columnHeaders()).toEqual(['Host', 'Service', 'CPU load'])
  })

  it('omits the service column when the setting is disabled', async () => {
    await renderWidget({
      columns: { show_service_description: false, show_bar_visualization: true }
    })
    expect(columnHeaders()).toEqual(['#', 'Host', 'CPU load'])
  })

  it('keeps the ranking order delivered by the backend', async () => {
    const { container } = await renderWidget()
    const hosts = [...container.querySelectorAll('tbody tr')].map((tr) =>
      tr.querySelectorAll('td')[1]!.textContent!.trim()
    )
    expect(hosts).toEqual(['host-b', 'host-a'])
  })

  it('shows the pre-formatted metric value with its unit set apart', async () => {
    await renderWidget()
    const row = screen.getByRole('row', { name: 'Rank 1' })
    expect(row).toHaveTextContent('20.00 %')
    expect(within(row).getByText('%')).toHaveClass('db-cmk-ranked-table__unit')
  })

  it('names the table after the widget title', async () => {
    await renderWidget()
    expect(screen.getByRole('table', { name: 'Top 10: CPU load' })).toBeInTheDocument()
  })

  it('names the actual number of entries in a default title', async () => {
    await renderWidget({}, { title: '$DEFAULT_TITLE$', effectiveTitle: 'CPU load: Top 10' })
    expect(screen.getByRole('table', { name: 'CPU load: Top 2' })).toBeInTheDocument()
    expect(screen.getByText('CPU load: Top 2')).toBeInTheDocument()
  })

  it('names its widget after the counted title', async () => {
    const onUpdateTitle = vi.fn()
    await renderWidget(
      {},
      { title: '$DEFAULT_TITLE$', effectiveTitle: 'CPU load: Top 10', onUpdateTitle }
    )
    expect(onUpdateTitle).toHaveBeenLastCalledWith('CPU load: Top 2')
  })

  it('names the actual number of entries in a title that embeds the default title', async () => {
    await renderWidget(
      {},
      { title: 'Linux: $DEFAULT_TITLE$', effectiveTitle: 'Linux: CPU load: Top 10' }
    )
    expect(screen.getByText('Linux: CPU load: Top 2')).toBeInTheDocument()
  })

  it('links hosts to Services of host and services to their monitoring view', async () => {
    await renderWidget()
    expect(screen.getByRole('link', { name: 'host-b' })).toHaveAttribute(
      'href',
      'monitor_host_services.py?host=host-b&site=heute'
    )
    expect(screen.getAllByRole('link', { name: 'CPU load' })[0]).toHaveAttribute(
      'href',
      'view.py?view_name=service&site=heute&host=host-b&service=CPU+load'
    )
  })

  it('names the monitoring view a host leads to on hover', async () => {
    await renderWidget()

    await userEvent.hover(screen.getByRole('link', { name: 'host-b' }))

    expect(await screen.findByText('Services of host', {}, { timeout: 2000 })).toBeInTheDocument()
  })

  it('links hosts and services to the inherited target with the filters and their own key', async () => {
    const site = { status: 'encoded' as const, variables: { site: 'heute' } }
    const host = { status: 'encoded' as const, variables: { host: 'host-b' } }
    const service = { status: 'encoded' as const, variables: { service: 'CPU load' } }
    const inherited = topList()
    endpoint.answerInThisTest({
      ...inherited,
      links: [
        {
          title: 'Linux hosts',
          location: { type: 'dashboards', name: 'linux' },
          include_context: true,
          include_time_range: true,
          show_filter_form: false,
          show_filters_and_time_range: true
        }
      ],
      entries: [
        {
          ...inherited.entries[0]!,
          host_link_properties: { links: [{ siteopt: site, host }] },
          service_link_properties: { links: [{ siteopt: site, host, service }] }
        }
      ]
    })
    await renderWidget(
      {
        contextual_link: {
          type: 'inherited',
          location: { type: 'dashboards', name: 'linux' },
          include_context: true,
          include_time_range: true,
          show_filter_form: false,
          show_filters_and_time_range: true
        }
      },
      { filters: { opthostgroup: { opthost_group: 'linux' } } }
    )

    expect(screen.getByRole('link', { name: 'host-b' })).toHaveAttribute(
      'href',
      'dashboard.py?name=linux&opthost_group=linux&site=heute&host=host-b&filled_in=filter&_show_filter_form=0'
    )
    expect(screen.getByRole('link', { name: 'CPU load' })).toHaveAttribute(
      'href',
      'dashboard.py?name=linux&opthost_group=linux&site=heute&host=host-b&service=CPU+load&filled_in=filter&_show_filter_form=0'
    )
  })

  it('lets a host choose among the named destinations of a custom link', async () => {
    const os = { status: 'encoded' as const, variables: { host_labels_1_vs_1_vs: 'os:linux' } }
    const custom = topList()
    const destination = {
      location: { type: 'views' as const, name: 'allhosts' },
      include_context: false,
      include_time_range: false,
      show_filter_form: false
    }
    endpoint.answerInThisTest({
      ...custom,
      links: [
        {
          ...destination,
          title: 'All hosts',
          description: 'Same OS',
          show_filters_and_time_range: true
        },
        {
          ...destination,
          title: 'Linux',
          show_filters_and_time_range: true,
          description: 'Linux dashboard',
          location: { type: 'dashboards', name: 'linux' }
        }
      ],
      entries: [
        {
          ...custom.entries[0]!,
          host_link_properties: { links: [{ host_labels: os }, {}] }
        }
      ]
    })
    await renderWidget({
      contextual_link: {
        type: 'custom',
        links: [
          { ...destination, description: 'Same OS', filters: [] },
          { ...destination, description: 'Linux dashboard', filters: [] }
        ],
        show_filters_and_time_range: true
      }
    })

    await userEvent.click(screen.getByRole('button', { name: 'host-b' }))
    await screen.findByRole('dialog')

    expect(screen.getByRole('link', { name: /^All hosts · Same OS/ })).toHaveAttribute(
      'href',
      'view.py?view_name=allhosts&host_labels_1_vs_1_vs=os%3Alinux&filled_in=filter&_show_filter_form=0&_dashboard_link=1'
    )
    expect(screen.getByRole('link', { name: /^Linux · Linux dashboard/ })).toHaveAttribute(
      'href',
      'dashboard.py?name=linux&filled_in=filter&_show_filter_form=0'
    )
  })

  it('leaves hosts and services unlinked when the widget links nowhere', async () => {
    await renderWidget({ contextual_link: { type: 'none' } })
    expect(screen.queryAllByRole('link')).toHaveLength(0)
    expect(screen.getByRole('cell', { name: 'host-b' })).toBeInTheDocument()
  })

  it('names the dashboard its built-in links leave', async () => {
    await renderWidget({}, { drillDownSource: 'Overview' })
    expect(screen.getByRole('link', { name: 'host-b' })).toHaveAttribute(
      'href',
      new URL(
        'monitor_host_services.py?host=host-b&site=heute&_drilled_from=Overview',
        window.location.href
      ).href
    )
  })

  it('suppresses the links on a public dashboard', async () => {
    await renderWidget({}, { isPublicDashboard: true })
    expect(screen.queryAllByRole('link')).toHaveLength(0)
    expect(screen.getByRole('cell', { name: 'host-b' })).toBeInTheDocument()
  })

  it('grows automatic bars from zero by their size, also for negative values', async () => {
    const base = topList()
    endpoint.answerInThisTest({
      ...base,
      value_range: { min_value: -10, max_value: 0 },
      entries: [
        { ...base.entries[0]!, metric: { ...base.entries[0]!.metric, value: -1 } },
        { ...base.entries[1]!, metric: { ...base.entries[1]!.metric, value: -10 } }
      ]
    })
    const { container } = await renderWidget()

    const fills = [...container.querySelectorAll<HTMLElement>('[class*="bar-fill"]')]
    expect(fills.map((fill) => fill.style.width)).toEqual(['10%', '100%'])
  })

  it('fills the bar of a lone entry', async () => {
    const single = topList()
    endpoint.answerInThisTest({
      ...single,
      value_range: { min_value: 20, max_value: 20 },
      entries: [single.entries[0]!]
    })
    const { container } = await renderWidget()

    const fill = container.querySelector<HTMLElement>('[class*="bar-fill"]')
    expect(fill!.style.width).toBe('100%')
  })

  it('shows loading rows, marked busy, until the top list arrives', () => {
    render(DashboardContentTopList, { props: props() })

    expect(screen.getByRole('table')).toHaveAttribute('aria-busy', 'true')
  })

  it('tells that nothing matches when there are no entries', async () => {
    endpoint.answerInThisTest(topList({ entries: [] }))
    await renderWidget()
    expect(
      screen.getByText('Nothing matches the widget filter in the selected time frame.')
    ).toBeVisible()
  })

  it('marks the table busy while a refresh runs', async () => {
    const componentProps = shallowRef(props())
    render(defineComponent({ setup: () => () => h(DashboardContentTopList, componentProps.value) }))
    await waitFor(() => expect(screen.getByRole('table')).not.toHaveAttribute('aria-busy'))

    componentProps.value = { ...componentProps.value, tick: 1 }

    await waitFor(() => expect(screen.getByRole('table')).toHaveAttribute('aria-busy', 'true'))
  })

  async function renderRefreshable() {
    const componentProps = shallowRef(props())
    render(defineComponent({ setup: () => () => h(DashboardContentTopList, componentProps.value) }))
    await screen.findByRole('cell', { name: 'host-a' })
    return componentProps
  }

  async function refresh(componentProps: Awaited<ReturnType<typeof renderRefreshable>>) {
    componentProps.value = { ...componentProps.value, tick: componentProps.value.tick + 1 }
    await waitFor(() => expect(screen.getByRole('table')).toHaveAttribute('aria-busy', 'true'))
    await waitFor(() => expect(screen.getByRole('table')).not.toHaveAttribute('aria-busy'))
  }

  it('keeps the table through a refresh', async () => {
    const componentProps = await renderRefreshable()
    const table = screen.getByRole('table')

    await refresh(componentProps)

    expect(screen.getByRole('table')).toBe(table)
  })

  it('replaces the table on a configuration change', async () => {
    const componentProps = await renderRefreshable()
    const table = screen.getByRole('table')

    componentProps.value = { ...props({ limit_to: 5 }), tick: 0 }

    await waitFor(() => expect(screen.getByRole('table')).not.toBe(table))
  })

  it('keeps each entry in its row when a refresh swaps their ranks', async () => {
    const componentProps = await renderRefreshable()
    const rowOfHostA = screen.getByRole('cell', { name: 'host-a' }).closest('tr')
    const [first, second] = topList().entries
    endpoint.answerInThisTest(topList({ entries: [second!, first!] }))

    await refresh(componentProps)

    expect(screen.getAllByRole('row')[1]).toBe(rowOfHostA)
  })

  it('draws the shown entries with the configuration they were fetched for', async () => {
    // Without motion, a change of the bars shows at once instead of easing in from the old ones.
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    endpoint.answerInThisTest(topList({ value_range: { min_value: 0, max_value: 40 } }))
    const componentProps = await renderRefreshable()
    const widths = () =>
      [...document.querySelectorAll<HTMLElement>('[class*="bar-fill"]')].map(
        (fill) => fill.style.width
      )

    componentProps.value = {
      ...props({ display_range: { type: 'fixed', unit: '', minimum: 0, maximum: 40 } }),
      tick: 0
    }
    await nextTick()

    expect(widths()).toEqual(['100%', '25%'])
  })

  it('tells that the data could not be loaded', async () => {
    endpoint.failInThisTest(503)
    render(DashboardContentTopList, { props: props() })

    expect(await screen.findByRole('alert')).toHaveTextContent('Data could not be loaded')
  })

  it('fetches again on retry', async () => {
    endpoint.failInThisTest(503)
    render(DashboardContentTopList, { props: props() })
    await screen.findByRole('alert')
    endpoint.answerInThisTest(topList())

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await screen.findByRole('cell', { name: 'host-a' })).toBeInTheDocument()
  })

  it('tells the age of the last data when a refresh fails', async () => {
    const componentProps = shallowRef(props())
    render(defineComponent({ setup: () => () => h(DashboardContentTopList, componentProps.value) }))
    await screen.findByRole('cell', { name: 'host-a' })
    endpoint.failInThisTest(503)

    componentProps.value = { ...componentProps.value, tick: 1 }

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Last successful update less than a minute ago.'
    )
  })

  it.each([
    [30, 'less than a minute'],
    [60, '1 minute'],
    [900, '15 minutes'],
    [7200, '2 hours'],
    [3 * 86400, '3 days']
  ])('marks an entry stale for %i s and tells its age', async (age, words) => {
    const base = topList()
    endpoint.answerInThisTest({
      ...base,
      entries: [base.entries[0]!, { ...base.entries[1]!, stale_age_seconds: age }]
    })
    await renderWidget()

    expect(screen.getAllByTitle(`Stale, last updated ${words} ago.`)).toHaveLength(1)
  })

  it('renders the conflicting-metrics table when the backend reports errors', async () => {
    endpoint.answerInThisTest(
      topList({
        errors: [
          {
            site_id: 'heute',
            host_name: 'host-c',
            service_description: 'Check_MK',
            check_command: 'check_mk-cpu.loads'
          }
        ]
      })
    )
    await renderWidget()
    expect(columnHeaders()).toEqual([
      '#',
      'Host',
      'Service',
      'CPU load',
      'Host',
      'Service',
      'Check command'
    ])
    expect(screen.getByRole('link', { name: 'check_mk-cpu.loads' })).toBeInTheDocument()
    expect(
      screen.getByRole('table', { name: 'Services with conflicting metrics' })
    ).toBeInTheDocument()
  })
})
