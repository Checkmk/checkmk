/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { describe, expect, it, vi } from 'vitest'
import { type PropType, defineComponent, h } from 'vue'

import type { PopupDialogProps } from '@/dashboard/components/PopupDialog.vue'
import PublicAccess from '@/dashboard/components/Wizard/wizards/dashboard-sharing/PublicAccess.vue'
import type { DashboardTokenModel } from '@/dashboard/components/Wizard/wizards/dashboard-sharing/api'
import { DashboardFeatures } from '@/dashboard/types/dashboard'

import { flushPromises } from '@tests/dashboard/utils'

import { dashboardTokenHandlers, useDashboardTokenRequests } from './dashboardTokenHandlers'

// The bare PopupDialog has no DialogTitle; reka-ui warns about that and the warning fails the test.
const popupDialogStub = defineComponent({
  props: {
    open: { type: Boolean, required: true },
    buttons: {
      type: Array as PropType<NonNullable<PopupDialogProps['buttons']>>,
      default: () => []
    },
    dismissal_button: Object as PropType<PopupDialogProps['dismissal_button']>
  },
  emits: ['close'],
  setup(props, { emit }) {
    return () =>
      props.open
        ? h('div', { role: 'dialog' }, [
            ...props.buttons.map((button) =>
              h('button', { 'data-testid': button.testId, onClick: button.onclick }, button.title)
            ),
            props.dismissal_button
              ? h('button', { onClick: () => emit('close') }, props.dismissal_button.title)
              : null
          ])
        : null
  }
})

const publicAccessSettingsStub = { template: '<div data-testid="public-access-settings" />' }

const tokens = useDashboardTokenRequests()
const server = useMswServer(...dashboardTokenHandlers(tokens))

// Also mock urlHandler.getSharedDashboardLink to return a predictable URL.
vi.mock('@/dashboard/utils', () => ({
  urlHandler: {
    getSharedDashboardLink: (tokenId: string) => `https://example.com/shared?token=${tokenId}`
  }
}))

const makeToken = (overrides: Partial<DashboardTokenModel> = {}): DashboardTokenModel => ({
  token_id: 'tok-abc',
  is_disabled: false,
  expires_at: null,
  issued_at: '',
  comment: '',
  ...overrides
})

const defaultKey = { name: 'my-dash', owner: 'admin' }

const renderPublicAccess = (
  props: {
    publicToken?: DashboardTokenModel | null
    dashboardFeatures?: DashboardFeatures
    hasRuntimeFilters?: boolean
  } = {}
) =>
  render(PublicAccess, {
    props: {
      dashboardKey: defaultKey,
      publicToken: null,
      dashboardFeatures: DashboardFeatures.UNRESTRICTED,
      hasRuntimeFilters: false,
      ...props
    },
    global: {
      stubs: {
        PopupDialog: popupDialogStub,
        PublicAccessSettings: publicAccessSettingsStub
      }
    }
  })

describe('PublicAccess', () => {
  describe('Without a public token', () => {
    it('shows the "Generate public link" button', () => {
      renderPublicAccess()
      expect(screen.getByRole('button', { name: 'Generate public link' })).toBeInTheDocument()
    })

    it('does not show the public URL area', () => {
      renderPublicAccess()
      expect(screen.queryByText('Public dashboard URL')).not.toBeInTheDocument()
    })

    it('does not show PublicAccessSettings', () => {
      renderPublicAccess()
      expect(screen.queryByTestId('public-access-settings')).not.toBeInTheDocument()
    })
  })

  describe('With an active public token (is_disabled=false)', () => {
    const token = makeToken({ token_id: 'tok-abc', is_disabled: false })

    it('shows the public dashboard URL label', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByText('Public dashboard URL')).toBeInTheDocument()
    })

    it('shows the shared link in the code block', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByText('https://example.com/shared?token=tok-abc')).toBeInTheDocument()
    })

    it('shows "Disable access" button when token is active', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByRole('button', { name: 'Disable access' })).toBeInTheDocument()
    })

    it('does not show "Enable access" button when token is active', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.queryByRole('button', { name: 'Enable access' })).not.toBeInTheDocument()
    })

    it('shows a "Delete" link', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByRole('link', { name: 'Delete' })).toBeInTheDocument()
    })

    it('shows PublicAccessSettings', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByTestId('public-access-settings')).toBeInTheDocument()
    })
  })

  describe('With a disabled public token (is_disabled=true)', () => {
    const token = makeToken({ is_disabled: true })

    it('shows "Enable access" button', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.getByRole('button', { name: 'Enable access' })).toBeInTheDocument()
    })

    it('does not show "Disable access" button', () => {
      renderPublicAccess({ publicToken: token })
      expect(screen.queryByRole('button', { name: 'Disable access' })).not.toBeInTheDocument()
    })
  })

  describe('Runtime filters warning', () => {
    it('shows RuntimeFiltersWarning instead of creating a token when hasRuntimeFilters=true', async () => {
      renderPublicAccess({ hasRuntimeFilters: true })

      await fireEvent.click(screen.getByRole('button', { name: 'Generate public link' }))
      await flushPromises()

      expect(screen.getByText("Public link can't be generated")).toBeInTheDocument()
      expect(tokens.created).toEqual([])
    })

    it('emits reviewFilters when the warning button is clicked', async () => {
      const { emitted } = renderPublicAccess({ hasRuntimeFilters: true })

      await fireEvent.click(screen.getByRole('button', { name: 'Generate public link' }))
      await fireEvent.click(screen.getByRole('button', { name: 'Review filters' }))

      expect(emitted()['reviewFilters']).toHaveLength(1)
    })

    it('shows RuntimeFiltersWarning when enabling an active token with runtime filters', async () => {
      const token = makeToken({ is_disabled: true })
      renderPublicAccess({ publicToken: token, hasRuntimeFilters: true })

      await fireEvent.click(screen.getByRole('button', { name: 'Enable access' }))

      expect(screen.getByText("Public link can't be generated")).toBeInTheDocument()
    })
  })

  describe('Create token flow', () => {
    it('creates a token and refreshes the dashboard settings', async () => {
      const { emitted } = renderPublicAccess()

      await fireEvent.click(screen.getByRole('button', { name: 'Generate public link' }))

      await waitFor(() => expect(emitted()['refreshDashboardSettings']).toHaveLength(1))
      expect(tokens.created).toHaveLength(1)
    })
  })

  describe('Delete token flow', () => {
    it('opens a confirmation dialog when "Delete" is clicked', async () => {
      renderPublicAccess({ publicToken: makeToken() })

      await fireEvent.click(screen.getByRole('link', { name: 'Delete' }))

      expect(screen.getByRole('dialog')).toBeInTheDocument()
    })

    it('deletes the token and refreshes the dashboard settings after the confirmation', async () => {
      const { emitted } = renderPublicAccess({ publicToken: makeToken() })

      await fireEvent.click(screen.getByRole('link', { name: 'Delete' }))
      await fireEvent.click(screen.getByRole('button', { name: 'Delete public link?' }))

      await waitFor(() => expect(emitted()['refreshDashboardSettings']).toHaveLength(1))
      expect(tokens.deleted).toHaveLength(1)
    })

    it('sends no delete request when the user cancels the dialog', async () => {
      renderPublicAccess({ publicToken: makeToken() })

      await fireEvent.click(screen.getByRole('link', { name: 'Delete' }))
      await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      await flushPromises()

      expect(tokens.deleted).toEqual([])
    })
  })

  describe('Disable access flow', () => {
    it('opens a confirmation dialog when "Disable access" is clicked', async () => {
      renderPublicAccess({ publicToken: makeToken({ is_disabled: false }) })

      await fireEvent.click(screen.getByRole('button', { name: 'Disable access' }))

      expect(screen.getByRole('dialog')).toBeInTheDocument()
    })

    it('disables the token and refreshes the dashboard settings after the confirmation', async () => {
      const { emitted } = renderPublicAccess({ publicToken: makeToken({ is_disabled: false }) })
      await fireEvent.click(screen.getByRole('button', { name: 'Disable access' }))
      await fireEvent.click(screen.getByTestId('disable-access-popup-action'))

      await waitFor(() => expect(emitted()['refreshDashboardSettings']).toHaveLength(1))
      expect(tokens.edited.map((edited) => edited.is_disabled)).toEqual([true])
    })
  })

  describe('Enable access flow', () => {
    it('opens a confirmation dialog when "Enable access" is clicked', async () => {
      renderPublicAccess({ publicToken: makeToken({ is_disabled: true }) })

      await fireEvent.click(screen.getByRole('button', { name: 'Enable access' }))

      expect(screen.getByRole('dialog')).toBeInTheDocument()
    })

    it('enables the token and refreshes the dashboard settings after the confirmation', async () => {
      const { emitted } = renderPublicAccess({ publicToken: makeToken({ is_disabled: true }) })

      await fireEvent.click(screen.getByRole('button', { name: 'Enable access' }))
      await fireEvent.click(screen.getByTestId('enable-access-popup-action'))

      await waitFor(() => expect(emitted()['refreshDashboardSettings']).toHaveLength(1))
      expect(tokens.edited.map((edited) => edited.is_disabled)).toEqual([false])
    })
  })

  describe('Action in progress', () => {
    it('disables the "Generate public link" button while a create action is in progress', async () => {
      server.use(
        restApiHttp.post(
          '/domain-types/dashboard_token/collections/all',
          () => new Promise<never>(() => {})
        )
      )

      renderPublicAccess()

      const button = screen.getByRole('button', { name: 'Generate public link' })
      await fireEvent.click(button)

      expect(button).toBeDisabled()
    })
  })
})
