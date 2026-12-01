/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { useWidgetKeys } from 'cmk-ui-library/lib/keyboardHelp'

/** The cheat sheet group of the keys the monitoring views handle. */
export function viewsHelpScope(): TranslatedString {
  const { _t } = usei18n()
  return _t('Views')
}

/** The keys the browser handles in a table view; the composables list their own keys. */
export function useTableKeyboardHelp(openDetails: TranslatedString): void {
  const { _t } = usei18n()
  useWidgetKeys(viewsHelpScope(), [
    {
      combo: ['Tab'],
      description: _t('Navigate through elements'),
      details: _t(
        'Tab and Shift+Tab move the focus to the next and the previous clickable element. While you type letters to search, they jump between the matches.'
      )
    },
    { combo: ['Enter'], description: _t('Sort by the column header in focus') },
    { combo: ['Enter'], description: openDetails },
    {
      combo: [' '],
      description: _t('Select the element in focus'),
      details: _t(
        "Selects a row's checkbox, and with the header checkbox all rows. On a quick filter chip it filters for unhandled problems."
      )
    }
  ])
}
