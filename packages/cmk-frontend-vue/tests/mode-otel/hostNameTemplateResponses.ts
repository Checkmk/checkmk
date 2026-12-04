/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { HttpResponse } from 'msw'

export const VALIDATE_HOST_NAME_TEMPLATE_URL =
  '/domain-types/dcd_telemetry_metrics/actions/validate_host_name_template/invoke'

/** The REST API's answer to a template it refuses for the given reason. */
export function hostNameTemplateRefusal(reason: string): HttpResponse<Record<string, unknown>> {
  return HttpResponse.json(
    {
      status: 400,
      title: 'Bad Request',
      detail: 'These fields have problems: body.host_name_template',
      fields: {
        'body.host_name_template': {
          type: 'value_error',
          loc: ['body', 'host_name_template'],
          msg: `Value error, ${reason}`
        }
      }
    },
    { status: 400 }
  )
}
