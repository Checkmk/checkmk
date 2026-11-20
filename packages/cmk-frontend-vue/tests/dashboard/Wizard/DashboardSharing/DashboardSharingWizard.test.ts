/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'
import { defineComponent, markRaw } from 'vue'

import DashboardSharingWizard from '@/dashboard/components/Wizard/wizards/dashboard-sharing/DashboardSharingWizard.vue'
import type { DashboardTokenModel } from '@/dashboard/components/Wizard/wizards/dashboard-sharing/api'
import { DashboardFeatures } from '@/dashboard/types/dashboard'

// markRaw: a reactive proxy can't be structuredClone'd under vitest.
const exampleToken: DashboardTokenModel = markRaw({
  token_id: 'tok-abc',
  is_disabled: false,
  expires_at: null,
  issued_at: '',
  comment: ''
})

const internalAccessStub = defineComponent({
  props: { dashboardUrl: { type: String, required: true } },
  template: '<div data-testid="internal-access" :data-url="dashboardUrl" />'
})

const publicAccessStub = { template: '<div data-testid="public-access" />' }

const STUBS = {
  // The bare CmkSlideIn has no DialogTitle; reka-ui warns about that
  // and the warning fails the test.
  CmkSlideIn: { template: '<div><slot /></div>' },
  InternalAccess: internalAccessStub,
  PublicAccess: publicAccessStub
}

const defaultProps = {
  dashboardKey: { name: 'my-dash', owner: 'admin' },
  publicToken: null,
  dashboardFeatures: DashboardFeatures.UNRESTRICTED,
  hasRuntimeFilters: false,
  mayLinkShare: true
}

function renderWizard(
  overrides: { mayLinkShare?: boolean; publicToken?: DashboardTokenModel } = {}
) {
  return render(DashboardSharingWizard, {
    global: { stubs: STUBS },
    props: { ...defaultProps, ...overrides }
  })
}

describe('DashboardSharingWizard', () => {
  describe('Rendering', () => {
    it('renders the "Configure sharing" heading', () => {
      renderWizard()
      expect(screen.getByText('Configure sharing')).toBeInTheDocument()
    })

    it('renders a "Close" button', () => {
      renderWizard()
      expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument()
    })

    it('renders the InternalAccess section', () => {
      renderWizard()
      expect(screen.getByTestId('internal-access')).toBeInTheDocument()
    })

    it('renders the PublicAccess section when the user may link-share', () => {
      renderWizard()
      expect(screen.getByTestId('public-access')).toBeInTheDocument()
    })

    it('hides the PublicAccess section without permission and without a link', () => {
      renderWizard({ mayLinkShare: false })
      expect(screen.queryByTestId('public-access')).not.toBeInTheDocument()
    })

    it('still shows the PublicAccess section without permission if a link exists', () => {
      renderWizard({ mayLinkShare: false, publicToken: exampleToken })
      expect(screen.getByTestId('public-access')).toBeInTheDocument()
    })
  })

  describe('dashboardUrl prop', () => {
    it('passes a non-empty URL string to InternalAccess', () => {
      renderWizard()
      const el = screen.getByTestId('internal-access')
      expect(el.dataset['url']).toBeTruthy()
    })

    it('uses window.location.href as the URL', () => {
      renderWizard()
      const el = screen.getByTestId('internal-access')
      // jsdom sets window.location.href; window.parent.location.href falls back to it.
      expect(el.dataset['url']).toContain('localhost')
    })
  })

  describe('Emits', () => {
    it('emits "close" when the Close button is clicked', async () => {
      const { emitted } = renderWizard()
      await fireEvent.click(screen.getByRole('button', { name: 'Close' }))
      expect(emitted()['close']).toHaveLength(1)
    })

    it('emits "close" when the X CloseButton icon is clicked', async () => {
      const { emitted } = renderWizard()
      const closeIconButton = screen.getByTestId('icon-x-close-button')
      await fireEvent.click(closeIconButton)
      expect(emitted()['close']).toHaveLength(1)
    })
  })
})
