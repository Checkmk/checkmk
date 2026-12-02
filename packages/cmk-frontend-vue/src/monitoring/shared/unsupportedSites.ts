/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'

export function unsupportedSitesHeading(sites: readonly string[]): TranslatedString {
  const { _tn } = usei18n()
  return _tn(
    '1 site runs an unsupported version',
    '%{count} sites run an unsupported version',
    sites.length,
    { count: sites.length }
  )
}

export function unsupportedSitesHint(sites: readonly string[]): TranslatedString {
  const { _tn } = usei18n()
  return _tn(
    'Site %{sites} runs an older version than the central site and is not shown here. Update it to the version of the central site, or use the classic views, which still show it.',
    'Sites %{sites} run an older version than the central site and are not shown here. Update them to the version of the central site, or use the classic views, which still show them.',
    sites.length,
    { sites: sites.join(', ') }
  )
}
