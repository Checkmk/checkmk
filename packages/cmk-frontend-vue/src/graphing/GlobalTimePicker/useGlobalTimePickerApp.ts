/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { GlobalTimePickerProps } from 'cmk-shared-typing/typescript/global_time_picker'

import { reloadPageContent } from '../GlobalRefreshControl/pageContentReload'
import { initGlobalTime } from './globalTimeState'
import { timeStartFromUrl } from './timeRangeUrl'
import { type GlobalTimePickerRange, useGlobalTimePickerRange } from './useGlobalTimePickerRange'

/** Starts the global time of a page from its time picker props and the URL. */
export function useGlobalTimePickerApp(props: GlobalTimePickerProps): GlobalTimePickerRange {
  const timePickerRange = useGlobalTimePickerRange(props.default_time_range)

  initGlobalTime({
    intervalSeconds: props.refresh.interval_seconds,
    start: timeStartFromUrl(new URL(window.location.href), props.refresh.starts_live),
    // Only a page whose rows the server rendered needs its content re-fetched; one made of graphs
    // alone leaves them to follow the tick.
    ...(props.refresh.reloads_page_content ? { strategy: reloadPageContent } : {})
  })

  return timePickerRange
}
