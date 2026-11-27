/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'

import ContextualLinkTrigger from '@/dashboard/components/ContextualLinkTrigger.vue'
import CmkSiteOverviewHostsFigure from '@/dashboard/components/figures/CmkSiteOverviewHostsFigure.vue'
import type { SiteOverviewHost, SiteOverviewHosts } from '@/dashboard/types/widget'

import { userOnFakeClock } from '../../../monitoring/shared/deferredClick'
import { pastMenuDelay } from '../menuDelay'
import { emulateFocusVisible } from './emulateFocusVisible'

function host(hostName: string, overrides: Partial<SiteOverviewHost> = {}): SiteOverviewHost {
  return {
    site_id: 'heute',
    host_name: hostName,
    state: 'UP',
    has_been_checked: true,
    in_downtime: false,
    num_services: 10,
    num_warn: 0,
    num_crit: 0,
    num_unknown: 0,
    link_properties: {
      links: [
        {
          siteopt: { status: 'encoded', variables: { site: 'heute' } },
          host: { status: 'encoded', variables: { host: hostName } }
        }
      ]
    },
    ...overrides
  }
}

const HOSTS: SiteOverviewHosts = {
  mode: 'hosts',
  links: [
    {
      title: 'Host',
      location: { type: 'views', name: 'host' },
      include_context: false,
      include_time_range: false,
      show_filter_form: false,
      show_filters_and_time_range: true
    }
  ],
  hosts: [host('alpha'), host('beta', { state: 'DOWN' })]
}

const TWO_LINKS: SiteOverviewHosts = {
  ...HOSTS,
  links: [...HOSTS.links, { ...HOSTS.links[0]!, title: 'Services' }],
  hosts: HOSTS.hosts.map((entry) => ({
    ...entry,
    link_properties: { links: [...entry.link_properties.links, ...entry.link_properties.links] }
  }))
}

function renderFigure(value: SiteOverviewHosts = HOSTS) {
  return render(CmkSiteOverviewHostsFigure, {
    props: {
      value,
      width: 400,
      height: 200,
      hexagonSize: 'default',
      filters: {}
    }
  })
}

async function hoverFirstHost(): Promise<void> {
  const [area] = document.querySelectorAll('rect')
  await fireEvent.pointerMove(area!, { clientX: 44, clientY: 49 })
}

async function openFirstHostMenu(): Promise<void> {
  await hoverFirstHost()
  screen.getByRole('button', { name: /^alpha,/ }).focus()
  await userEvent.keyboard('{Enter}')
  await screen.findByRole('dialog')
  await screen.findByText('Host is up')
}

function highlights(): Element[] {
  return [...document.querySelectorAll('.db-hexagon-grid-figure__highlight')]
}

describe('CmkSiteOverviewHostsFigure', () => {
  emulateFocusVisible()

  it('highlights the hovered host only', async () => {
    renderFigure()

    await hoverFirstHost()

    expect(highlights()).toHaveLength(1)
  })

  it('keeps the host highlighted while its menu is open', async () => {
    renderFigure(TWO_LINKS)

    await openFirstHostMenu()

    expect(highlights()).toHaveLength(1)
  })

  it('removes the highlight once the pointer leaves', async () => {
    renderFigure()
    await hoverFirstHost()

    await fireEvent.pointerLeave(document.querySelector('svg g')!)

    expect(highlights()).toHaveLength(0)
  })

  it('keeps the tooltip and the menu of a host after the pointer leaves', async () => {
    renderFigure(TWO_LINKS)
    await openFirstHostMenu()

    await fireEvent.pointerLeave(document.querySelector('svg g')!)

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Host is up')).toBeInTheDocument()
  })

  it('lets the tooltip go once a refresh takes the menu of a host away', async () => {
    const { rerender } = renderFigure(TWO_LINKS)
    await openFirstHostMenu()

    await rerender({ value: { ...HOSTS, links: [] } })

    expect(screen.queryByText('Host is up')).toBeNull()
  })

  it('closes the menu of a host once a refresh puts another host in its place', async () => {
    const { rerender } = renderFigure(TWO_LINKS)
    await openFirstHostMenu()

    await rerender({ value: { ...TWO_LINKS, hosts: [...TWO_LINKS.hosts].reverse() } })

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('shows no tooltip again once a click away closes the menu of a host', async () => {
    renderFigure(TWO_LINKS)
    await openFirstHostMenu()

    await userEvent.setup({ pointerEventsCheck: 0 }).click(document.body)

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.queryByText('Host is up')).toBeNull()
  })

  it('closes the menu of a host on Escape', async () => {
    renderFigure(TWO_LINKS)
    await openFirstHostMenu()

    await userEvent.keyboard('{Escape}')

    expect(screen.queryByRole('dialog')).toBeNull()
    expect(await screen.findByText('Host is up')).toBeInTheDocument()
  })

  it('shows the tooltip of the host keyboard focus is on', async () => {
    renderFigure()

    await userEvent.tab()

    expect(await screen.findByText('Host is up')).toBeInTheDocument()
  })

  it('hides the tooltip of the focused host on Escape', async () => {
    renderFigure()
    await userEvent.tab()
    await screen.findByText('Host is up')

    await userEvent.keyboard('{Escape}')

    expect(screen.queryByText('Host is up')).toBeNull()
  })

  it('moves keyboard focus to the next host on ArrowRight', async () => {
    renderFigure()
    await userEvent.tab()
    const alpha = document.activeElement

    await userEvent.keyboard('{ArrowRight}')

    expect(document.activeElement).not.toBe(alpha)
    expect(document.activeElement).toHaveAccessibleName(/^beta,/)
  })

  it('moves keyboard focus to the next host on ArrowRight while a menu opened by focus shows', async () => {
    const user = userOnFakeClock()
    renderFigure()
    await user.tab()
    await pastMenuDelay()
    screen.getByRole('dialog')

    await user.keyboard('{ArrowRight}')

    expect(document.activeElement).toHaveAccessibleName(/^beta,/)
  })

  it('keeps one link, with keyboard focus, on the host the pointer moves to', async () => {
    renderFigure(TWO_LINKS)
    screen.getByRole('button', { name: /^alpha,/ }).focus()
    await userEvent.keyboard('{ArrowRight}')

    await hoverFirstHost()

    expect(screen.getAllByRole('button')).toHaveLength(1)
    expect(document.activeElement).toHaveAccessibleName(/^alpha,/)
  })

  it('names a host by its state for screen readers', () => {
    renderFigure()

    expect(screen.getByRole('link', { name: /^alpha, Host is up/ })).toBeInTheDocument()
  })

  it('marks the tooltip of a host with several links with the menu arrow', async () => {
    renderFigure(TWO_LINKS)

    await hoverFirstHost()

    expect(
      (await screen.findByText('Host is up'))
        .closest('.cmk-pointer-tooltip')!
        .querySelector('.db-contextual-link-anchor__arrow')
    ).not.toBeNull()
  })

  it('shows the data and the links of a hovered host in one menu', async () => {
    const user = userOnFakeClock()
    renderFigure()
    await hoverFirstHost()

    await user.hover(screen.getByRole('link', { name: /^alpha,/ }))
    await pastMenuDelay()

    const menu = screen.getByRole('dialog', { name: 'Redirects to' })
    expect(menu).toHaveTextContent('Host is up')
    expect(within(menu).getByRole('link', { name: /^Host/ })).toHaveAttribute(
      'href',
      expect.stringContaining('host=alpha')
    )
  })

  it('closes the menu of a host once a menu opens in another widget', async () => {
    const user = userOnFakeClock()
    renderFigure(TWO_LINKS)
    await openFirstHostMenu()
    render(ContextualLinkTrigger, {
      props: {
        links: TWO_LINKS.links,
        linkProperties: TWO_LINKS.hosts[0]!.link_properties,
        filters: {}
      },
      slots: { default: '<span>Other widget</span>' }
    })

    await user.hover(screen.getByRole('button', { name: 'Other widget' }))
    await pastMenuDelay()

    expect(screen.queryByText('Host is up')).toBeNull()
    expect(screen.getByRole('dialog')).toHaveTextContent('Redirects to')
  })

  it('names the hosts by their state in its accessible name', () => {
    renderFigure()

    expect(screen.getByRole('figure')).toHaveAccessibleName('2 hosts, 1 OK, 1 down')
  })

  it('renders an anchor to the hovered host', async () => {
    renderFigure()

    await hoverFirstHost()

    expect(screen.getByRole('link', { name: /^alpha,/ })).toHaveAttribute(
      'href',
      expect.stringContaining('host=alpha')
    )
  })

  it('shows the hovered host in a tooltip', async () => {
    renderFigure()

    await hoverFirstHost()

    expect(await screen.findByText('Host is up')).toBeInTheDocument()
  })

  it('draws the inner hexagons above the outer hexagons of every state', () => {
    const { container } = renderFigure({
      ...HOSTS,
      hosts: [host('alpha'), host('beta', { num_warn: 2 }), host('gamma', { num_crit: 1 })]
    })

    const fills = [...container.querySelectorAll('path')]
      .map((path) => path.style.fill)
      .filter((fill) => fill !== '')
    expect(fills.at(-1)).toBe('var(--background-muted)')
  })

  it('sizes its root SVG and view box from its props', () => {
    renderFigure()

    const svg = screen.getByRole('figure')
    expect(svg).toHaveAttribute('width', '400')
    expect(svg).toHaveAttribute('height', '200')
    expect(svg).toHaveAttribute('viewBox', '0 0 400 200')
  })
})
