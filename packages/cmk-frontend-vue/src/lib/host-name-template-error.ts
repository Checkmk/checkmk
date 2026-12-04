/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

/**
 * The reason a REST API endpoint refused a host name template, read from the field errors of its
 * 400 problem.
 *
 * Only a template that is the sole problem is returned, so no other problem goes unseen when the
 * reason is shown at the template field.
 */
export function hostNameTemplateErrorOf(body: unknown): string | undefined {
  const fields = (body as { fields?: unknown } | null | undefined)?.fields
  if (typeof fields !== 'object' || fields === null) {
    return undefined
  }
  const [field, ...others] = Object.values(fields)
  if (field === undefined || others.length > 0) {
    return undefined
  }
  const { loc, msg } = field as { loc?: unknown; msg?: unknown }
  return Array.isArray(loc) && loc.at(-1) === 'host_name_template' && typeof msg === 'string'
    ? msg.replace(/^Value error,\s*/, '')
    : undefined
}
