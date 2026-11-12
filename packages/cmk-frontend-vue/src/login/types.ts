/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { SamlConnection } from 'cmk-shared-typing/typescript/session_expired'
import type { TwoFactorAuth } from 'cmk-shared-typing/typescript/two_factor_auth'

export type ReloginOutcome =
  | { status: 'success' }
  | { status: 'invalid_credentials'; message?: string }
  | { status: 'needs_login_page' }
  | { status: 'failed' }
  | { status: 'second_factor'; methods: TwoFactorAuth }
  | { status: 'further_steps'; url: string }

export type ReloginAttempt = (username: string, password: string) => Promise<ReloginOutcome>

export type { SamlConnection }

export type SamlReloginOutcome = { status: 'success' } | { status: 'failed'; message: string }

export interface SamlRelogin {
  connections: SamlConnection[]
  login: (connection: SamlConnection) => Promise<SamlReloginOutcome>
}

export type SecondFactorCodeMethod = 'totp_credentials' | 'backup_codes'

export type SecondFactorOutcome =
  | { status: 'success' }
  | { status: 'invalid_code' }
  | { status: 'failed'; message: string }

export interface SecondFactorVerification {
  verifyCode: (method: SecondFactorCodeMethod, code: string) => Promise<SecondFactorOutcome>
  verifySecurityKey: () => Promise<SecondFactorOutcome>
}
