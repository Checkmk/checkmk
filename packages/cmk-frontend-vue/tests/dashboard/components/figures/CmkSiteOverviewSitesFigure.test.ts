/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen, within } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'

import CmkSiteOverviewSitesFigure from '@/dashboard/components/figures/CmkSiteOverviewSitesFigure.vue'
import type { SiteOverviewSites } from '@/dashboard/types/widget'

import { emulateFocusVisible } from './emulateFocusVisible'

const SITES: SiteOverviewSites = {
  mode: 'sites',
  links: [
    {
      title: 'Site',
      location: { type: 'dashboards', name: 'site' },
      include_context: true,
      include_time_range: false,
      show_filter_form: false,
      show_filters_and_time_range: true
    }
  ],
  sites: [
    {
      status: 'online',
      site_id: 'heute',
      alias: 'Local site',
      parts: [
        { category: 'critical', count: 1 },
        { category: 'unknown', count: 0 },
        { category: 'warning', count: 0 },
        { category: 'downtime', count: 0 },
        { category: 'ok', count: 4 }
      ],
      link_properties: {
        links: [{ siteopt: { status: 'encoded', variables: { site: 'heute' } } }]
      }
    },
    { status: 'down', site_id: 'remote', alias: 'Remote site' }
  ]
}

const TWO_LINKS: SiteOverviewSites = {
  ...SITES,
  links: [...SITES.links, { ...SITES.links[0]!, title: 'Hosts' }],
  sites: SITES.sites.map((site) =>
    site.status === 'online'
      ? {
          ...site,
          link_properties: { links: [...site.link_properties.links, ...site.link_properties.links] }
        }
      : site
  )
}

function renderFigure(value: SiteOverviewSites = SITES) {
  return render(CmkSiteOverviewSitesFigure, {
    props: {
      value,
      width: 400,
      height: 200,
      hexagonSize: 'default',
      filters: {}
    }
  })
}

async function openSiteMenu(): Promise<HTMLElement> {
  const site = screen.getByRole('button', { name: /^Local site,/ })
  await fireEvent.pointerMove(site)
  site.focus()
  await userEvent.keyboard('{Enter}')
  await screen.findByRole('dialog')
  await screen.findByText('hosts in total')
  return site
}

describe('CmkSiteOverviewSitesFigure', () => {
  emulateFocusVisible()

  it('renders an anchor for every online site and none for a site that is down', () => {
    renderFigure()

    expect(screen.getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual([
      expect.stringContaining('site=heute')
    ])
  })

  it('labels every site with its alias', () => {
    renderFigure()

    expect(screen.getByText('Local site')).toBeInTheDocument()
    expect(screen.getByText('Remote site')).toBeInTheDocument()
  })

  it('shows the host counts of a hovered site without links in a tooltip', async () => {
    renderFigure({ ...SITES, links: [] })

    await fireEvent.pointerMove(screen.getByLabelText(/^Local site,/))

    expect(await screen.findByText('hosts in total')).toBeInTheDocument()
  })

  it('shows no tooltip for a hovered site with a link menu', async () => {
    renderFigure()

    await fireEvent.pointerMove(screen.getByRole('link'))

    expect(screen.queryByText('hosts in total')).toBeNull()
  })

  it('keeps the tooltip and the menu of a site after the pointer leaves', async () => {
    renderFigure(TWO_LINKS)
    const site = (await openSiteMenu()).closest('g')!

    await fireEvent.pointerLeave(site)

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('hosts in total')).toBeInTheDocument()
  })

  it('shows the data and the links of a site in one menu', async () => {
    renderFigure(TWO_LINKS)

    await openSiteMenu()

    const menu = screen.getByRole('dialog', { name: 'Open' })
    expect(menu).toHaveTextContent('hosts in total')
    expect(within(menu).getByRole('link', { name: /^Hosts/ })).toHaveAttribute(
      'href',
      expect.stringContaining('site=heute')
    )
  })

  it('lets the tooltip go once a refresh takes the menu of a site away', async () => {
    const { rerender } = renderFigure(TWO_LINKS)
    await openSiteMenu()

    await rerender({ value: { ...SITES, links: [] } })

    expect(screen.queryByText('hosts in total')).toBeNull()
  })

  it('shows the tooltip of an offline site keyboard focus is on', async () => {
    renderFigure()

    screen.getByRole('img', { name: /^Remote site,/ }).focus()

    expect(await screen.findByText('This site is currently down.')).toBeInTheDocument()
  })

  it('hides the tooltip of the focused site on Escape', async () => {
    renderFigure()
    screen.getByRole('img', { name: /^Remote site,/ }).focus()
    await screen.findByText('This site is currently down.')

    await userEvent.keyboard('{Escape}')

    expect(screen.queryByText('This site is currently down.')).toBeNull()
  })

  it('names a site by its state for screen readers', () => {
    renderFigure()

    expect(
      screen.getByRole('img', { name: 'Remote site, This site is currently down.' })
    ).toBeInTheDocument()
  })

  it('shows the missing icon for a site with an unknown status', () => {
    const { container } = renderFigure({
      ...SITES,
      sites: [{ status: 'unknown', site_id: 'remote', alias: 'Remote site' }]
    })

    expect(container.querySelector('image')).toHaveAttribute(
      'href',
      expect.stringContaining('icon_site_missing')
    )
  })

  it('sizes its root SVG and view box from its props', () => {
    renderFigure()

    const svg = screen.getByRole('figure')
    expect(svg).toHaveAttribute('width', '400')
    expect(svg).toHaveAttribute('height', '200')
    expect(svg).toHaveAttribute('viewBox', '0 0 400 200')
  })
})
