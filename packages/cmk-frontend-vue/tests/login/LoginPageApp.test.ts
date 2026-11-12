/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'

import LoginPageApp from '@/login/LoginPageApp.vue'

const SITE = `${location.origin}`

const server = useMswServer()

const originalLocation = window.location
const assign = vi.fn<(url: string) => void>()

beforeEach(() => {
  assign.mockClear()
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { href: `${SITE}/login.py`, search: '', assign }
  })
})

afterEach(() => {
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
})

function renderPage(
  extra: {
    origtarget?: string
    error?: string
    saml_connections?: { id: string; name: string }[]
  } = {}
) {
  return render(LoginPageApp, {
    props: { origtarget: 'index.py', saml_connections: [], ...extra }
  })
}

async function logIn(): Promise<void> {
  await userEvent.type(screen.getByLabelText('Username:'), 'cmkadmin')
  await userEvent.type(screen.getByLabelText('Password:'), 'cmk')
  await userEvent.click(screen.getByRole('button', { name: 'Login' }))
}

test('takes the user to the page they wanted to open once logged in', async () => {
  server.use(
    untypedHttp.post(`${SITE}/login.py`, async ({ request }) => {
      const body = new URLSearchParams(await request.text())
      return HttpResponse.json({ status: 'logged_in', redirect_url: body.get('_origtarget') })
    })
  )
  renderPage({ origtarget: 'bookmark_lists.py' })

  await logIn()

  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith('bookmark_lists.py'))
})

test('logs in through a SAML connection of the site, for the page the user wanted', async () => {
  renderPage({ origtarget: 'bookmark_lists.py', saml_connections: [{ id: 'idp', name: 'Okta' }] })

  await userEvent.click(screen.getByRole('button', { name: 'Login with Okta' }))

  expect(assign).toHaveBeenCalledWith('saml_sso.py?RelayState=idp%2Cbookmark_lists.py')
})

test('keeps the field ids the login page always had', () => {
  renderPage()

  expect(screen.getByLabelText('Username:')).toHaveAttribute('id', 'input_user')
  expect(screen.getByLabelText('Password:')).toHaveAttribute('id', 'input_pass')
  expect(screen.getByRole('button', { name: 'Login' })).toHaveAttribute('id', '_login')
})

test('shows the error the server rendered the page with', () => {
  renderPage({ error: 'User is locked' })

  expect(screen.getByRole('alert')).toHaveTextContent('User is locked')
})

test('tells why the server rejected the login', async () => {
  server.use(
    untypedHttp.post(`${SITE}/login.py`, () =>
      HttpResponse.json({ status: 'rejected', message: 'User is timed out' })
    )
  )
  renderPage()

  await userEvent.type(screen.getByLabelText('Username:'), 'cmkadmin')
  await userEvent.type(screen.getByLabelText('Password:'), 'wrong')
  await userEvent.click(screen.getByRole('button', { name: 'Login' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('User is timed out')
})
