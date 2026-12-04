/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { CmkApiError } from 'cmk-ui-library/lib/error'
import client, { unwrap } from 'cmk-ui-library/lib/rest-api-client/client'

import { hostNameTemplateErrorOf } from '@/lib/host-name-template-error'

/** Names the hosts after the service that sends the data, as before the template was asked for. */
export const DEFAULT_HOST_NAME_TEMPLATE = '$RESOURCE_ATTR.service.name$'

/**
 * Why the DCD connection would refuse the template, empty if it accepts it.
 *
 * The rules live in the backend; the DCD API checks the template without creating a connection.
 * Throws on any failure other than a refusal, which says nothing about the template.
 */
export async function hostNameTemplateErrors(
  hostNameTemplate: string,
  t: (s: string) => string
): Promise<string[]> {
  if (hostNameTemplate === '') {
    return [t('Enter a host name template, for example $RESOURCE_ATTR.service.name$.')]
  }
  try {
    unwrap(
      await client.POST(
        '/domain-types/dcd_telemetry_metrics/actions/validate_host_name_template/invoke',
        {
          params: { header: { 'Content-Type': 'application/json' } },
          body: { host_name_template: hostNameTemplate }
        }
      )
    )
  } catch (error) {
    if (error instanceof CmkApiError && error.statusCode === 400) {
      return [hostNameTemplateErrorOf(error.body) ?? error.message]
    }
    throw error
  }
  return []
}
