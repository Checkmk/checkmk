/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { vi } from 'vitest'

import { LoginClient } from '@/login/loginClient'

const SITE = `${location.origin}`

const TWO_FACTOR = { totp_credentials: true, webauthn_credentials: false, backup_codes: true }

let loginBody: URLSearchParams | null = null

function loginAnswering(answer: object) {
  return untypedHttp.post(`${SITE}/login.py`, async ({ request }) => {
    loginBody = new URLSearchParams(await request.text())
    return HttpResponse.json(answer)
  })
}

const server = useMswServer()

beforeEach(() => {
  loginBody = null
})

test('posts the username and password like the login form, asking for JSON', async () => {
  server.use(loginAnswering({ status: 'logged_in' }))

  await new LoginClient().login('cmkadmin', 'cmk')

  expect(loginBody?.get('_username')).toBe('cmkadmin')
  expect(loginBody?.get('_password')).toBe('cmk')
  expect(loginBody?.get('_login')).toBe('1')
  expect(loginBody?.get('_response')).toBe('json')
})

test.each([
  { answer: { status: 'logged_in' }, expected: { status: 'success' } },
  {
    answer: { status: 'rejected', message: 'User is locked' },
    expected: { status: 'invalid_credentials', message: 'User is locked' }
  },
  {
    answer: { status: 'second_factor_auth_needed', two_factor: TWO_FACTOR },
    expected: { status: 'second_factor', methods: TWO_FACTOR }
  },
  {
    answer: { status: 'password_change_needed', redirect_url: 'user_change_pw.py' },
    expected: { status: 'further_steps', url: 'user_change_pw.py' }
  },
  {
    answer: { status: 'second_factor_setup_needed', redirect_url: 'user_two_factor_enforce.py' },
    expected: { status: 'further_steps', url: 'user_two_factor_enforce.py' }
  }
])('reads the answer $answer.status as $expected.status', async ({ answer, expected }) => {
  server.use(loginAnswering(answer))

  expect(await new LoginClient().login('cmkadmin', 'cmk')).toEqual(expected)
})

test('reports a failing login request', async () => {
  server.use(untypedHttp.post(`${SITE}/login.py`, () => new HttpResponse(null, { status: 500 })))

  expect(await new LoginClient().login('cmkadmin', 'cmk')).toEqual({ status: 'failed' })
})

test('reports an answer that is no JSON', async () => {
  server.use(untypedHttp.post(`${SITE}/login.py`, () => HttpResponse.html('<html></html>')))

  expect(await new LoginClient().login('cmkadmin', 'cmk')).toEqual({ status: 'failed' })
})

test('rejects an invalid second factor code', async () => {
  server.use(
    untypedHttp.post(`${SITE}/user_login_two_factor.py`, () =>
      HttpResponse.json({ message: 'Invalid code', reason: 'invalid_code' }, { status: 401 })
    )
  )

  expect(await new LoginClient().verifyCode('totp_credentials', '000000')).toEqual({
    status: 'invalid_code'
  })
})

test('accepts a valid second factor code', async () => {
  server.use(
    untypedHttp.post(`${SITE}/user_login_two_factor.py`, () =>
      HttpResponse.json({ status: 'OK', redirect: 'index.py' })
    )
  )

  expect(await new LoginClient().verifyCode('backup_codes', 'backup-1234')).toEqual({
    status: 'success'
  })
})

test('opens the login page to come back to the current page', () => {
  const assign = vi.fn<(url: string) => void>()
  const location = { href: `${SITE}/dashboard.py?name=main`, search: '?name=main', assign }

  new LoginClient(location as unknown as Location).openLoginPage()

  expect(assign).toHaveBeenCalledWith('login.py?_origtarget=dashboard.py%3Fname%3Dmain')
})

test('posts the target it was made for', async () => {
  server.use(loginAnswering({ status: 'logged_in', redirect_url: 'view.py?view_name=allhosts' }))

  await new LoginClient(window.location, 'view.py?view_name=allhosts').login('cmkadmin', 'cmk')

  expect(loginBody?.get('_origtarget')).toBe('view.py?view_name=allhosts')
})

test.each([
  { answer: { status: 'logged_in', redirect_url: 'view.py' }, next: 'view.py' },
  {
    answer: {
      status: 'second_factor_auth_needed',
      two_factor: TWO_FACTOR,
      redirect_url: 'user_login_two_factor.py'
    },
    next: 'user_login_two_factor.py'
  },
  {
    answer: { status: 'password_change_needed', redirect_url: 'user_change_pw.py' },
    next: 'user_change_pw.py'
  }
])('continues to the page the server names after $answer.status', async ({ answer, next }) => {
  server.use(loginAnswering(answer))
  const assign = vi.fn<(url: string) => void>()
  const location = { href: `${SITE}/login.py`, search: '', assign }

  void new LoginClient(location as unknown as Location, 'index.py').loginAndContinue(
    'cmkadmin',
    'cmk'
  )

  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith(next))
})

test('stays for another try after a rejection', async () => {
  server.use(loginAnswering({ status: 'rejected', message: 'User is locked' }))
  const assign = vi.fn<(url: string) => void>()
  const location = { href: `${SITE}/login.py`, search: '', assign }

  const outcome = await new LoginClient(location as unknown as Location).loginAndContinue(
    'cmkadmin',
    'cmk'
  )

  expect(outcome).toEqual({ status: 'invalid_credentials', message: 'User is locked' })
  expect(assign).not.toHaveBeenCalled()
})
