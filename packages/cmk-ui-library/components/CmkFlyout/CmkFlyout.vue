<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { useWidgetKeys } from 'cmk-ui-library/lib/keyboardHelp'
import { useFloatingBoundary } from 'cmk-ui-library/lib/useFloatingTarget'
import useId from 'cmk-ui-library/lib/useId'
import { computed, useTemplateRef } from 'vue'

import type { FlyoutProps, FlyoutSlots, TriggerAria } from './types'
import { useFlyoutDismiss } from './useFlyoutDismiss'
import { useFlyoutFloating } from './useFlyoutFloating'
import { useFlyoutFocus } from './useFlyoutFocus'
import { useFlyoutNesting } from './useFlyoutNesting'

const props = defineProps<FlyoutProps>()

const emit = defineEmits<{
  /** The user dismissed the flyout (Escape, outside press, or focus leaving). The owner reacts by
   * writing `open = false`; `CmkFlyout` never closes itself. */
  (e: 'cancel'): void
}>()

defineSlots<FlyoutSlots>()

const { _t } = usei18n()
useWidgetKeys(_t('Flyout'), [{ combo: ['Escape'], description: _t('Close') }])

const isOpen = (): boolean => props.open

const rootRef = useTemplateRef<HTMLElement>('rootRef')
const popupRef = useTemplateRef<HTMLElement>('popupRef')

const popupId = useId()

const triggerAria = computed<TriggerAria>(() => ({
  'aria-haspopup': 'dialog',
  'aria-expanded': props.open,
  'aria-controls': props.open ? popupId : undefined
}))

const { hasOpenChild } = useFlyoutNesting(isOpen)
const { onFocusOut } = useFlyoutDismiss({
  open: isOpen,
  root: () => rootRef.value,
  hasOpenChild,
  onDismiss: () => emit('cancel')
})
useFlyoutFocus(isOpen, { popup: () => popupRef.value, restoreFocus: () => props.restoreFocus() })

const floatingBoundary = useFloatingBoundary()
useFlyoutFloating({
  enabled: () => props.floating === true,
  open: isOpen,
  reference: rootRef,
  popup: popupRef,
  boundary: () => floatingBoundary.value,
  align: () => props.align ?? 'start'
})

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && props.open && !hasOpenChild()) {
    event.preventDefault()
    emit('cancel')
  }
}
</script>

<template>
  <div
    ref="rootRef"
    class="cmk-flyout"
    :class="{
      'cmk-flyout--open': open,
      'cmk-flyout--floating': floating,
      'cmk-flyout--align-end': align === 'end'
    }"
    @keydown="onKeydown"
    @focusout="onFocusOut"
  >
    <div class="cmk-flyout__trigger">
      <slot name="trigger" :open="open" :aria="triggerAria" />
    </div>
    <div
      v-if="open"
      :id="popupId"
      ref="popupRef"
      class="cmk-flyout__popup"
      role="dialog"
      :aria-label="label"
      tabindex="-1"
    >
      <slot />
    </div>
  </div>
</template>

<style scoped>
.cmk-flyout {
  position: relative;
  display: inline-block;
}

.cmk-flyout__popup {
  position: absolute;

  /* Overlap the trigger's bottom border so the two borders coincide: no gap, no double border. */
  top: calc(100% - 1px);
  left: 0;
  z-index: var(--z-index-modal-popup);
  display: flex;
  flex-direction: column;
  min-width: max-content;
  background: var(--cmk-flyout-popup-bg, var(--ux-theme-1));
  border: 1px solid var(--cmk-flyout-popup-border-color, var(--default-form-element-border-color));
  border-radius: var(--border-radius);
  color: var(--font-color);
}

/* Measured and capped as one box, borders included. */
.cmk-flyout--floating > .cmk-flyout__popup {
  box-sizing: border-box;
}

.cmk-flyout--align-end:not(.cmk-flyout--floating) > .cmk-flyout__popup {
  right: 0;
  left: auto;
}

/* Square the popup's top-left corner where the trigger meets it. A floating popup stands apart. */
.cmk-flyout--open:not(.cmk-flyout--floating) > .cmk-flyout__popup {
  border-top-left-radius: 0;
}

.cmk-flyout--open.cmk-flyout--align-end:not(.cmk-flyout--floating) > .cmk-flyout__popup {
  border-top-left-radius: var(--border-radius);
  border-top-right-radius: 0;
}

.cmk-flyout--open:not(.cmk-flyout--floating) > .cmk-flyout__trigger {
  position: relative;
  z-index: calc(var(--z-index-modal-popup) + 1);
}
</style>
