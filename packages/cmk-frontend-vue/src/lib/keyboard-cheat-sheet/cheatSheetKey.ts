/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { type Ref, onBeforeUnmount, ref } from 'vue'

type Subscriber = (state: boolean) => void

const visibleSubscribers = new Set<Subscriber>()
let visible = false

export function isNestedFrame(): boolean {
  return window.parent !== window.top || !!document.body?.classList.contains('dashlet')
}

export function showCheatSheet(next: boolean): void {
  if (next === visible) {
    return
  }
  visible = next
  for (const subscriber of visibleSubscribers) {
    subscriber(visible)
  }
}

export function isCheatSheetVisible(): boolean {
  return visible
}

export function subscribeCheatSheetVisible(subscriber: Subscriber): () => void {
  visibleSubscribers.add(subscriber)
  return () => {
    visibleSubscribers.delete(subscriber)
  }
}

export function useCheatSheetVisible(): Ref<boolean> {
  const state = ref(visible)
  const subscriber: Subscriber = (next) => {
    state.value = next
  }
  visibleSubscribers.add(subscriber)
  onBeforeUnmount(() => {
    visibleSubscribers.delete(subscriber)
  })
  return state
}
