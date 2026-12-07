/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import { CmkApiError } from 'cmk-ui-library/lib/error'
import client, { unwrap } from 'cmk-ui-library/lib/rest-api-client/client'

export type DeletedUsers = components['schemas']['DeletedUsersModel']
export type UserToDelete = components['schemas']['UserToDeleteModel']

export async function deleteUsers(users: UserToDelete[]): Promise<DeletedUsers> {
  return unwrap(
    await client.POST('/domain-types/user_config/actions/bulk-delete/invoke', {
      params: { header: { 'Content-Type': 'application/json' } },
      body: { users }
    })
  )
}

export type HandedOverElement = components['schemas']['HandedOverElementModel']

export async function previewDelete(users: UserToDelete[]): Promise<HandedOverElement[]> {
  const preview = unwrap(
    await client.POST('/domain-types/user_config/actions/preview-bulk-delete/invoke', {
      params: { header: { 'Content-Type': 'application/json' } },
      body: { users }
    })
  )
  return preview.planned
}

/** The message of an error, with the reasons a refused request gives for its fields, if any. */
export function errorMessageOf(error: unknown): string {
  if (error instanceof CmkApiError) {
    const { title, fields } = (error.body ?? {}) as { title?: unknown; fields?: unknown }
    const reasons =
      typeof fields === 'object' && fields !== null
        ? Object.values(fields).flatMap((field) => {
            const msg = (field as { msg?: unknown } | null)?.msg
            return typeof msg === 'string' ? [msg.replace(/^Value error,\s*/, '')] : []
          })
        : []
    if (reasons.length > 0) {
      return typeof title === 'string' ? `${title}: ${reasons.join('; ')}` : reasons.join('; ')
    }
  }
  return error instanceof Error ? error.message : String(error)
}
