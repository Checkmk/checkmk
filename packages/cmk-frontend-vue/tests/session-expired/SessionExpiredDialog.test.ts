/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'

import type {
  ReloginAttempt,
  ReloginOutcome,
  SamlRelogin,
  SecondFactorVerification
} from '@/login/types'
import SessionExpiredDialog from '@/session-expired/SessionExpiredDialog.vue'

const BACKUP_CODES_ONLY = {
  totp_credentials: false,
  webauthn_credentials: false,
  backup_codes: true
}

function renderDialog(
  relogin: ReloginAttempt,
  extra: {
    saml?: SamlRelogin
    secondFactor?: SecondFactorVerification
    passwordLogin?: boolean
  } = {}
) {
  return render(SessionExpiredDialog, {
    props: { open: true, relogin, username: 'cmkadmin', ...extra }
  })
}

function answering(outcome: ReloginOutcome): ReloginAttempt {
  return vi.fn(() => Promise.resolve(outcome))
}

async function logIn(password: string): Promise<void> {
  await userEvent.type(await screen.findByLabelText('Password:'), password)
  await userEvent.click(screen.getByRole('button', { name: 'Login' }))
}

test('logs in with the prefilled username and the entered password', async () => {
  const relogin = answering({ status: 'success' })
  renderDialog(relogin)

  await logIn('cmk')

  expect(relogin).toHaveBeenCalledWith('cmkadmin', 'cmk')
})

test('offers to reload the page once logged in again', async () => {
  const { emitted } = renderDialog(answering({ status: 'success' }))

  await logIn('cmk')
  await userEvent.click(await screen.findByRole('button', { name: 'Reload page' }))

  expect(emitted('reload')).toHaveLength(1)
})

test('says that the username or password is incorrect', async () => {
  renderDialog(answering({ status: 'invalid_credentials' }))

  await logIn('wrong')

  expect(
    await screen.findByText('Incorrect username or password. Please try again.')
  ).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Reload page' })).not.toBeInTheDocument()
})

test('tells why the server rejected the login', async () => {
  renderDialog(answering({ status: 'invalid_credentials', message: 'User is locked' }))

  await logIn('cmk')

  expect(await screen.findByText('User is locked')).toBeInTheDocument()
})

test('disables the form while the login runs', async () => {
  renderDialog(() => new Promise<ReloginOutcome>(() => {}))

  await logIn('cmk')

  expect(screen.getByLabelText('Username:')).toBeDisabled()
  expect(screen.getByLabelText('Password:')).toBeDisabled()
})

test('closes and stays on the page', async () => {
  const { emitted } = renderDialog(answering({ status: 'success' }))

  await userEvent.click(await screen.findByRole('button', { name: 'Close and stay on page' }))

  expect(emitted('close')).toHaveLength(1)
})

test('says that Checkmk could not be reached when the login fails', async () => {
  renderDialog(answering({ status: 'failed' }))

  await logIn('cmk')

  expect(
    await screen.findByText('Checkmk could not be reached. Try again, or reload the page.')
  ).toBeInTheDocument()
})

test('treats a rejected login like a failed one', async () => {
  renderDialog(() => Promise.reject(new Error('network down')))

  await logIn('cmk')

  expect(
    await screen.findByText('Checkmk could not be reached. Try again, or reload the page.')
  ).toBeInTheDocument()
})

test('focuses the password again after a failed attempt', async () => {
  renderDialog(answering({ status: 'invalid_credentials' }))

  await logIn('wrong')

  await vi.waitFor(() => expect(screen.getByLabelText('Password:')).toHaveFocus())
})

test('sends the user to the login page when the login needs further steps', async () => {
  const { emitted } = renderDialog(answering({ status: 'needs_login_page' }))

  await logIn('cmk')
  await userEvent.click(await screen.findByRole('button', { name: 'Go to login page' }))

  expect(emitted('openLoginPage')).toHaveLength(1)
  expect(screen.queryByLabelText('Password:')).not.toBeInTheDocument()
})

test('can be closed while the login runs', async () => {
  const { emitted } = renderDialog(() => new Promise<ReloginOutcome>(() => {}))

  await logIn('cmk')
  await userEvent.click(screen.getByRole('button', { name: 'Close and stay on page' }))

  expect(emitted('close')).toHaveLength(1)
})

test('ignores a login that finishes after the dialog was closed', async () => {
  let finish: (outcome: ReloginOutcome) => void = () => {}
  const { rerender } = renderDialog(
    () =>
      new Promise<ReloginOutcome>((resolve) => {
        finish = resolve
      })
  )

  await logIn('cmk')
  await rerender({ open: false })
  await rerender({ open: true })
  finish({ status: 'success' })

  await vi.waitFor(() => expect(screen.getByLabelText('Password:')).toBeEnabled())
  expect(screen.queryByRole('button', { name: 'Reload page' })).not.toBeInTheDocument()
})

test('logs in with a configured SAML connection', async () => {
  const connection = { id: 'azure', name: 'Microsoft Entra ID' }
  const login = vi.fn(() => Promise.resolve({ status: 'success' as const }))
  renderDialog(answering({ status: 'success' }), { saml: { connections: [connection], login } })

  await userEvent.click(
    await screen.findByRole('button', { name: 'Login with Microsoft Entra ID' })
  )

  expect(login).toHaveBeenCalledWith(connection)
  expect(await screen.findByRole('button', { name: 'Reload page' })).toBeInTheDocument()
})

test('asks for the second factor after the password', async () => {
  const verifyCode = vi.fn(() => Promise.resolve({ status: 'success' as const }))
  renderDialog(answering({ status: 'second_factor', methods: BACKUP_CODES_ONLY }), {
    secondFactor: { verifyCode, verifySecurityKey: vi.fn() }
  })

  await logIn('cmk')
  await userEvent.type(await screen.findByLabelText('Enter backup code'), 'backup-1234')
  await userEvent.click(screen.getByRole('button', { name: 'Submit' }))

  expect(verifyCode).toHaveBeenCalledWith('backup_codes', 'backup-1234')
  expect(await screen.findByRole('button', { name: 'Reload page' })).toBeInTheDocument()
})

test('says that the second factor code is invalid', async () => {
  renderDialog(answering({ status: 'second_factor', methods: BACKUP_CODES_ONLY }), {
    secondFactor: {
      verifyCode: () => Promise.resolve({ status: 'invalid_code' }),
      verifySecurityKey: vi.fn()
    }
  })

  await logIn('cmk')
  await userEvent.type(await screen.findByLabelText('Enter backup code'), 'wrong')
  await userEvent.click(screen.getByRole('button', { name: 'Submit' }))

  expect(await screen.findByText('Invalid backup code')).toBeInTheDocument()
})

test('sends the user to the login page for a second factor it cannot ask for', async () => {
  const { emitted } = renderDialog(
    answering({ status: 'second_factor', methods: BACKUP_CODES_ONLY })
  )

  await logIn('cmk')
  await userEvent.click(await screen.findByRole('button', { name: 'Go to login page' }))

  expect(emitted('openLoginPage')).toHaveLength(1)
})

test('sends to the login page of a site without a password login', async () => {
  const { emitted } = renderDialog(answering({ status: 'success' }), { passwordLogin: false })

  await userEvent.click(await screen.findByRole('button', { name: 'Log in again' }))

  expect(screen.queryByLabelText('Password:')).not.toBeInTheDocument()
  expect(emitted('openLoginPage')).toHaveLength(1)
})

test('reloads the page right away when another user logs in', async () => {
  const { emitted } = renderDialog(answering({ status: 'success' }))

  await userEvent.clear(await screen.findByLabelText('Username:'))
  await userEvent.type(screen.getByLabelText('Username:'), 'someone-else')
  await logIn('secret')

  await vi.waitFor(() => expect(emitted('reload')).toHaveLength(1))
  expect(screen.queryByText('You are logged in again')).not.toBeInTheDocument()
})
