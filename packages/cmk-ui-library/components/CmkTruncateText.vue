<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { type ComputedRef, computed } from 'vue'

export interface TruncateTextSegment {
  /**
   * Keeps the text after the last separator visible, e.g. `-` for host names or ` ` for service
   * names. A separator other than whitespace starts the kept text. Text without the separator
   * truncates at the end.
   */
  separator: string
  /** Looks for the separator only before the first occurrence of this, e.g. `.` to skip a domain. */
  before?: string | undefined
}

const {
  text: rawText,
  suffixCount = 6,
  segment
} = defineProps<{
  text: TranslatedString | ComputedRef<TranslatedString>
  suffixCount?: number
  /** Keeps a name's last segment visible instead of the last `suffixCount` characters. */
  segment?: TruncateTextSegment | undefined
}>()

const text = computed(() => (typeof rawText === 'string' ? rawText : rawText.value))

const splitAt = computed(() => {
  if (segment === undefined) {
    return Math.max(0, text.value.length - suffixCount)
  }
  const { separator, before } = segment
  const searchEnd = before ? text.value.indexOf(before) : -1
  const index = (searchEnd === -1 ? text.value : text.value.slice(0, searchEnd)).lastIndexOf(
    separator
  )
  const segmentStart = index + separator.length
  if (separator === '' || index <= 0 || segmentStart >= text.value.length) {
    return text.value.length
  }
  return separator.trim() === '' ? segmentStart : index
})

const startText = computed(() => text.value.slice(0, splitAt.value))
const endText = computed(() => text.value.slice(splitAt.value))
</script>

<template>
  <span class="cmk-truncate-text" :aria-label="text" :title="text"
    ><span v-if="startText" class="cmk-truncate-text__start">{{ startText }}</span
    ><span v-if="endText" class="cmk-truncate-text__end">{{ endText }}</span></span
  >
</template>

<style scoped>
.cmk-truncate-text {
  display: flex;
  align-items: baseline;
  white-space: nowrap;
  overflow: hidden;
}

.cmk-truncate-text__start {
  overflow: hidden;
  text-overflow: ellipsis;
  flex-shrink: 1;
  white-space: pre;
}

/* Only once the start is down to its ellipsis, the end gets one of its own: it leaves the
   start room for that ellipsis, so a shortened end still shows that the start was cut. */
.cmk-truncate-text__end {
  flex-shrink: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: pre;
}

.cmk-truncate-text__start + .cmk-truncate-text__end {
  max-width: calc(100% - 1em);
}
</style>
