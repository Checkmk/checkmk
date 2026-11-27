<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
Lets a click on a widget element choose among its links. The menu is portalled, so it opens
from inside SVG figures too. The slot is the trigger, so the caller renders and styles it.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import {
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuPortal,
  DropdownMenuRoot,
  DropdownMenuTrigger
} from 'reka-ui'

import { useSinglePopup } from '@/dashboard/composables/useSinglePopup'
import type { ContextualLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

import ContextualLinkEntryRow from './ContextualLinkEntryRow.vue'
import HtmlBoundary from './HtmlBoundary.vue'

const { _t } = usei18n()

defineProps<{
  entries: ContextualLinkEntry[]
  inSvg?: boolean
}>()

const open = defineModel<boolean>('open', { default: false })

useSinglePopup(open, () => (open.value = false))
</script>

<template>
  <DropdownMenuRoot v-model:open="open" :modal="false">
    <DropdownMenuTrigger as-child>
      <slot />
    </DropdownMenuTrigger>
    <HtmlBoundary :in-svg="inSvg">
      <DropdownMenuPortal>
        <DropdownMenuContent class="cmk-vue-app db-contextual-link-menu" :side-offset="4">
          <DropdownMenuLabel class="db-contextual-link-menu__heading">
            {{ _t('Redirects to') }}
          </DropdownMenuLabel>
          <DropdownMenuItem v-for="(entry, index) in entries" :key="index" as-child>
            <a :href="entry.href" class="db-contextual-link-menu__item">
              <ContextualLinkEntryRow :entry="entry" />
            </a>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenuPortal>
    </HtmlBoundary>
  </DropdownMenuRoot>
</template>
