/**
 * Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { confirm_on_form_leave } from '@/modules/forms'
import {
  insert_before,
  sync_box_column_header_offsets,
  sync_column_header_offsets
} from '@/modules/layout'
import { render_qr_code } from '@/modules/qrcode_rendering'
import { lock_and_redirect } from '@/modules/sites'
import { render_stats_table } from '@/modules/tracking_display'
import { fix_simplebar_scroll_to_id_in_chrome } from '@/modules/utils'

type CallableFunctionArguments = { [key: string]: string }
type CallableFunction = (
  node: HTMLElement,
  options: CallableFunctionArguments
) => void | Promise<void>
// See cmk.gui.htmllib.generator:KnownTSFunction
// The type on the Python side and the available keys in this dictionary MUST MATCH.
const callable_functions: { [name: string]: CallableFunction } = {
  render_stats_table: render_stats_table,
  render_qr_code: render_qr_code,
  insert_before: insert_before,
  sync_box_column_header_offsets: sync_box_column_header_offsets,
  sync_column_header_offsets: sync_column_header_offsets,
  lock_and_redirect: lock_and_redirect,
  fix_simplebar_scroll_to_id_in_chrome: fix_simplebar_scroll_to_id_in_chrome,
  confirm_on_form_leave: confirm_on_form_leave
}

export function init_callable_ts_functions(element: Element | Document) {
  // See cmk.gui.htmllib.generator:HTMLWriter.call_ts_function
  element.querySelectorAll<HTMLElement>('*[data-cmk_call_ts_function]').forEach((container, _) => {
    const data = container.dataset
    const function_name: string = data.cmk_call_ts_function!
    // One function that fails must neither keep the others from being called nor, when the content
    // of a view is reloaded, stop the view from refreshing itself.
    const log_failure = (error: unknown) =>
      console.error(`Calling the TS function ${function_name} failed:`, error)
    try {
      let args: CallableFunctionArguments // arguments is a restricted name in JavaScript
      if (data.cmk_call_ts_arguments) {
        args = JSON.parse(data.cmk_call_ts_arguments)
      } else {
        args = {}
      }
      const ts_function = callable_functions[function_name]
      // The function has the responsibility to take the container and do it's thing with it.
      Promise.resolve(ts_function(container, args)).catch(log_failure)
    } catch (error) {
      log_failure(error)
    }
  })
}
