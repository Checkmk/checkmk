/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { LoginResponse } from 'cmk-shared-typing/typescript/login_response'

import type {
  ReloginOutcome,
  SamlConnection,
  SamlReloginOutcome,
  SecondFactorCodeMethod,
  SecondFactorOutcome,
  SecondFactorVerification
} from '@/login/types'
import {
  AuthFailureError,
  completeWebAuthnLogin,
  verifyCode
} from '@/two-factor-auth/twoFactorAuthService'

const LOGIN_PAGE = 'login.py'
const TWO_FACTOR_PAGE = 'user_login_two_factor.py'

export class LoginClient implements SecondFactorVerification {
  private nextPage: string | null = null

  constructor(
    private readonly location: Location = window.location,
    private readonly target: string | null = null
  ) {}

  async login(username: string, password: string): Promise<ReloginOutcome> {
    const body = new URLSearchParams({
      _login: '1',
      _username: username,
      _password: password,
      _origtarget: this.target ?? 'index.py',
      _response: 'json'
    })
    let answer: LoginResponse
    try {
      const response = await fetch(LOGIN_PAGE, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: body.toString()
      })
      if (!response.ok) {
        return { status: 'failed' }
      }
      answer = (await response.json()) as LoginResponse
    } catch {
      return { status: 'failed' }
    }
    this.nextPage = answer.redirect_url ?? null
    return LoginClient.outcomeOf(answer)
  }

  async loginAndContinue(username: string, password: string): Promise<ReloginOutcome> {
    const outcome = await this.login(username, password)
    if (outcome.status === 'invalid_credentials' || outcome.status === 'failed') {
      return outcome
    }
    this.continue()
    return new Promise<ReloginOutcome>(() => {})
  }

  continue(): void {
    this.location.assign(this.nextPage ?? this.target ?? 'index.py')
  }

  private static outcomeOf(answer: LoginResponse): ReloginOutcome {
    switch (answer.status) {
      case 'logged_in':
        return { status: 'success' }
      case 'rejected':
        return answer.message === undefined
          ? { status: 'invalid_credentials' }
          : { status: 'invalid_credentials', message: answer.message }
      case 'second_factor_auth_needed':
        return answer.two_factor === undefined
          ? { status: 'failed' }
          : { status: 'second_factor', methods: answer.two_factor }
      case 'password_change_needed':
      case 'second_factor_setup_needed':
        return answer.redirect_url === undefined
          ? { status: 'failed' }
          : { status: 'further_steps', url: answer.redirect_url }
    }
  }

  async verifyCode(method: SecondFactorCodeMethod, code: string): Promise<SecondFactorOutcome> {
    try {
      await verifyCode(code, method, this.target ?? 'index.py', TWO_FACTOR_PAGE)
      return { status: 'success' }
    } catch (error) {
      if (error instanceof AuthFailureError && error.reason === 'invalid_code') {
        return { status: 'invalid_code' }
      }
      return {
        status: 'failed',
        message: error instanceof Error ? error.message : String(error)
      }
    }
  }

  async verifySecurityKey(): Promise<SecondFactorOutcome> {
    try {
      await completeWebAuthnLogin(null)
      return { status: 'success' }
    } catch (error) {
      const lines =
        error && typeof error === 'object' && 'lines' in error ? (error.lines as string[]) : []
      return { status: 'failed', message: lines.join(' ') }
    }
  }

  loginWithSaml(connection: SamlConnection): Promise<SamlReloginOutcome> {
    const relayState = `${connection.id},${this.target ?? this.currentPage()}`
    this.location.assign(`saml_sso.py?${new URLSearchParams({ RelayState: relayState })}`)
    return new Promise<SamlReloginOutcome>(() => {})
  }

  openLoginPage(): void {
    this.location.assign(
      `${LOGIN_PAGE}?${new URLSearchParams({ _origtarget: this.currentPage() })}`
    )
  }

  reload(): void {
    this.location.reload()
  }

  private currentPage(): string {
    return `${LoginClient.pageOf(this.location.href)}${this.location.search}`
  }

  private static pageOf(url: string): string {
    const path = new URL(url, window.location.href).pathname
    return path.substring(path.lastIndexOf('/') + 1)
  }
}
