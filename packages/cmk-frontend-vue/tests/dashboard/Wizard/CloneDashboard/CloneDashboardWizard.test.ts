/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { fireEvent, render, screen } from '@testing-library/vue'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import CloneDashboardWizard from '@/dashboard/components/Wizard/wizards/dashboard-clone/CloneDashboardWizard.vue'
import { DashboardLayout, DashboardOwnerType } from '@/dashboard/types/dashboard'

import { dashboardMetadata, dashboardMetadataListHandler } from '@tests/dashboard/apiHandlers'

import { flushPromises, wrapInSuspense } from '../../utils.ts'

const visibilityPropertiesStub = { template: '<div data-testid="visibility-properties-stub" />' }

const generalPropertiesStub = { template: '<div data-testid="general-properties-stub" />' }

const server = useMswServer(dashboardMetadataListHandler([], { allOwners: true }))

function serveDashboardsOfAdmin(...names: string[]): void {
  server.use(
    dashboardMetadataListHandler(
      names.map((name) => dashboardMetadata(name, name, 'admin')),
      { allOwners: true }
    )
  )
}

const defaultGeneralSettings = {
  title: { text: 'My Dashboard', render: true, include_context: false },
  menu: { topic: 'monitoring', sort_index: 0, is_show_more: false, search_terms: [] },
  visibility: { hide_in_monitor_menu: false, hide_in_drop_down_menus: false, share: 'no' }
}

const defaultProps = {
  referenceDashboardId: 'my_dashboard',
  referenceDashboardRestrictedToSingle: [] as string[],
  referenceDashboardLayoutType: DashboardLayout.RESPONSIVE_GRID,
  referenceDashboardType: DashboardOwnerType.BUILT_IN,
  availableLayouts: [DashboardLayout.RESPONSIVE_GRID, DashboardLayout.RELATIVE_GRID],
  loggedInUser: 'admin'
}

async function renderWizard(
  props: Partial<
    typeof defaultProps & {
      referenceDashboardGeneralSettings: typeof defaultGeneralSettings
      preselectedLayout: DashboardLayout
    }
  > = {},
  callbacks: {
    onCloneDashboard?: (...args: unknown[]) => void
    onCancelClone?: () => void
  } = {}
) {
  const mergedProps = {
    ...defaultProps,
    referenceDashboardGeneralSettings: structuredClone(defaultGeneralSettings),
    ...props,
    ...callbacks
  }
  render(wrapInSuspense(CloneDashboardWizard, { props: mergedProps }), {
    global: {
      stubs: {
        VisibilityProperties: visibilityPropertiesStub,
        GeneralProperties: generalPropertiesStub
      }
    }
  })
  await flushPromises()
}

describe('CloneDashboardWizard', () => {
  beforeEach(() => {
    // Catch output from Suspense component informing its unstable nature
    vi.spyOn(console, 'info').mockImplementation(() => {})
  })

  describe('Render', () => {
    it('should render the Clone dashboard title', async () => {
      await renderWizard()
      expect(await screen.findByText('Clone dashboard')).toBeInTheDocument()
    })

    it('should render the Clone button', async () => {
      await renderWizard()
      expect(await screen.findByRole('button', { name: 'Clone' })).toBeInTheDocument()
    })

    it('should render the Cancel button', async () => {
      await renderWizard()
      expect(await screen.findByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    })

    it('should render the GeneralProperties component', async () => {
      await renderWizard()
      expect(await screen.findByTestId('general-properties-stub')).toBeInTheDocument()
    })

    it('should render the VisibilityProperties component', async () => {
      await renderWizard()
      expect(await screen.findByTestId('visibility-properties-stub')).toBeInTheDocument()
    })

    it('should render the Dashboard type label', async () => {
      await renderWizard()
      expect(await screen.findByText('Dashboard type')).toBeInTheDocument()
    })
  })

  describe('Dashboard scope display', () => {
    it('should show "Unrestricted" when referenceDashboardRestrictedToSingle is empty', async () => {
      await renderWizard({ referenceDashboardRestrictedToSingle: [] })
      expect(await screen.findByText('Unrestricted')).toBeInTheDocument()
    })

    it('should show the single info value when referenceDashboardRestrictedToSingle has one entry', async () => {
      await renderWizard({ referenceDashboardRestrictedToSingle: ['host'] })
      expect(await screen.findByText('host')).toBeInTheDocument()
    })

    it('should show comma-joined values when referenceDashboardRestrictedToSingle has multiple entries', async () => {
      await renderWizard({ referenceDashboardRestrictedToSingle: ['host', 'service'] })
      expect(await screen.findByText('host, service')).toBeInTheDocument()
    })
  })

  describe('cancel-clone event', () => {
    it('should emit "cancel-clone" when the Cancel button is clicked', async () => {
      const onCancelClone = vi.fn()
      await renderWizard({}, { onCancelClone })
      await fireEvent.click(screen.getByRole('button', { name: /Cancel/i }))
      expect(onCancelClone).toHaveBeenCalledOnce()
    })
  })

  describe('clone-dashboard event', () => {
    it('should emit "clone-dashboard" with correct payload when Clone is clicked with valid data', async () => {
      const onCloneDashboard = vi.fn()
      await renderWizard({}, { onCloneDashboard })
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      expect(onCloneDashboard).toHaveBeenCalledOnce()
      const [dashboardId, settings, layout] = onCloneDashboard.mock.calls[0]!
      expect(dashboardId).toBe('my_dashboard')
      expect(settings).toBeDefined()
      expect(layout).toBe(DashboardLayout.RESPONSIVE_GRID)
    })

    it('should not emit "clone-dashboard" when the unique ID is in use', async () => {
      serveDashboardsOfAdmin('my_dashboard')
      const onCloneDashboard = vi.fn()
      await renderWizard({}, { onCloneDashboard })
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      expect(onCloneDashboard).not.toHaveBeenCalled()
    })
  })

  describe('Dashboard naming based on owner type', () => {
    it('keeps the ID and the name of a built-in dashboard', async () => {
      const onCloneDashboard = vi.fn()
      await renderWizard(
        {
          referenceDashboardId: 'built_in_dash',
          referenceDashboardType: DashboardOwnerType.BUILT_IN
        },
        { onCloneDashboard }
      )
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      const [dashboardId, settings] = onCloneDashboard.mock.calls[0]!
      expect(dashboardId).toBe('built_in_dash')
      expect(settings).toMatchObject({ title: { text: 'My Dashboard' } })
    })

    it('adds the _clone suffix to the ID and the name of a custom dashboard', async () => {
      const onCloneDashboard = vi.fn()
      await renderWizard(
        { referenceDashboardId: 'custom_dash', referenceDashboardType: DashboardOwnerType.CUSTOM },
        { onCloneDashboard }
      )
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      const [dashboardId, settings] = onCloneDashboard.mock.calls[0]!
      expect(dashboardId).toBe('custom_dash_clone')
      expect(settings).toMatchObject({ title: { text: 'My Dashboard_clone' } })
    })

    it('counts up the ID of a custom dashboard whose clone ID is in use', async () => {
      serveDashboardsOfAdmin('custom_dash_clone')
      const onCloneDashboard = vi.fn()
      await renderWizard(
        { referenceDashboardId: 'custom_dash', referenceDashboardType: DashboardOwnerType.CUSTOM },
        { onCloneDashboard }
      )
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      const [dashboardId] = onCloneDashboard.mock.calls[0]!
      expect(dashboardId).toBe('custom_dash_clone_1')
    })

    it('leaves the title of the reference dashboard untouched', async () => {
      const referenceDashboardGeneralSettings = structuredClone(defaultGeneralSettings)

      await renderWizard({
        referenceDashboardType: DashboardOwnerType.CUSTOM,
        referenceDashboardGeneralSettings
      })

      expect(referenceDashboardGeneralSettings.title.text).toBe('My Dashboard')
    })
  })

  describe('Layout choice', () => {
    const anchoredReference = {
      referenceDashboardLayoutType: DashboardLayout.RELATIVE_GRID,
      availableLayouts: [DashboardLayout.RESPONSIVE_GRID, DashboardLayout.RELATIVE_GRID]
    }
    const conversionNote = () => screen.queryByRole('status')

    it('offers the responsive layout for an anchored dashboard', async () => {
      await renderWizard(anchoredReference)

      expect(screen.getByRole('radio', { name: 'Responsive' })).toBeInTheDocument()
    })

    it('offers no responsive layout in an edition without it', async () => {
      await renderWizard({
        ...anchoredReference,
        availableLayouts: [DashboardLayout.RELATIVE_GRID]
      })

      expect(screen.queryByRole('radio', { name: 'Responsive' })).not.toBeInTheDocument()
    })

    it('keeps the anchored layout selected for an anchored dashboard', async () => {
      await renderWizard(anchoredReference)

      expect(screen.getByRole('radio', { name: 'Anchored' })).toBeChecked()
    })

    it('selects the responsive layout when it is preselected', async () => {
      await renderWizard({
        ...anchoredReference,
        preselectedLayout: DashboardLayout.RESPONSIVE_GRID
      })

      expect(screen.getByRole('radio', { name: 'Responsive' })).toBeChecked()
    })

    it('shows no conversion note while the anchored layout stays selected', async () => {
      await renderWizard(anchoredReference)

      expect(conversionNote()).not.toBeInTheDocument()
    })

    it('shows the conversion note once the responsive layout is chosen', async () => {
      const user = userEvent.setup()
      await renderWizard(anchoredReference)

      await user.click(screen.getByRole('radio', { name: 'Responsive' }))

      expect(conversionNote()).toBeInTheDocument()
    })
  })

  describe('Layout handling', () => {
    it('should use RELATIVE_GRID layout when reference is RELATIVE_GRID', async () => {
      const onCloneDashboard = vi.fn()
      await renderWizard(
        { referenceDashboardLayoutType: DashboardLayout.RELATIVE_GRID },
        { onCloneDashboard }
      )
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      const [, , layout] = onCloneDashboard.mock.calls[0]!
      expect(layout).toBe(DashboardLayout.RELATIVE_GRID)
    })

    it('should use RESPONSIVE_GRID layout when reference is RESPONSIVE_GRID', async () => {
      const onCloneDashboard = vi.fn()
      await renderWizard(
        { referenceDashboardLayoutType: DashboardLayout.RESPONSIVE_GRID },
        { onCloneDashboard }
      )
      await fireEvent.click(screen.getByRole('button', { name: 'Clone' }))
      await flushPromises()

      const [, , layout] = onCloneDashboard.mock.calls[0]!
      expect(layout).toBe(DashboardLayout.RESPONSIVE_GRID)
    })
  })
})
