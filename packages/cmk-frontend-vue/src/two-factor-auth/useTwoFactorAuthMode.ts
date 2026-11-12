/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { TwoFactorAuth } from 'cmk-shared-typing/typescript/two_factor_auth'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type Ref, ref } from 'vue'

import type { AuthMode } from './twoFactorAuth'

export interface TwoFactorAuthFailure {
  heading: TranslatedString
  text: TranslatedString
}

export interface TwoFactorAuthMode {
  mode: Ref<AuthMode>
  initialMode: AuthMode
  invalidCodeFailure: () => TwoFactorAuthFailure
  authenticationFailure: (text?: TranslatedString) => TwoFactorAuthFailure
}

export function useTwoFactorAuthMode(methods: TwoFactorAuth): TwoFactorAuthMode {
  const { _t } = usei18n()

  const enabledModes = (Object.entries(methods) as [AuthMode, boolean][])
    .filter(([, enabled]) => enabled)
    .map(([mode]) => mode)

  const initialMode: AuthMode =
    enabledModes.length > 1 ? 'multipleEnabled' : (enabledModes[0] ?? 'backup_codes')

  const mode = ref<AuthMode>(initialMode)

  function authenticationFailure(text?: TranslatedString): TwoFactorAuthFailure {
    return { heading: _t('Authentication failed'), text: text ?? _t('Please try again.') }
  }

  function invalidCodeFailure(): TwoFactorAuthFailure {
    switch (mode.value) {
      case 'totp_credentials':
        return {
          heading: _t('Incorrect or expired authenticator code'),
          text: _t('Use the latest generated code.')
        }
      case 'backup_codes':
        return {
          heading: _t('Invalid backup code'),
          text: _t(
            'Try a different backup code or contact your Checkmk admin to restore your account.'
          )
        }
      default:
        return authenticationFailure()
    }
  }

  return { mode, initialMode, invalidCodeFailure, authenticationFailure }
}
