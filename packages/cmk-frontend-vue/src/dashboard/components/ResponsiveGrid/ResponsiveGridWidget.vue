<!--
Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { ref } from 'vue'

import DashboardContent from '@/dashboard/components/DashboardContent/DashboardContent.vue'
import type { ContentProps } from '@/dashboard/components/DashboardContent/types'
import MissingFiltersMsg from '@/dashboard/components/DashboardFilterSettings/MissingFiltersMsg.vue'
import type { WidgetEmitTimeRange } from '@/dashboard/types/widget'

import ResponsiveGridWidgetButton from './ResponsiveGridWidgetButton.vue'

const { _t } = usei18n()

interface Props {
  spec: ContentProps
  isEditing: boolean
  rows: number
}
const { spec, isEditing, rows } = defineProps<Props>()
const dataTitle = ref<string>()

defineEmits<
  {
    'click:edit': []
    'click:clone': []
    'click:delete': []
  } & WidgetEmitTimeRange
>()
</script>

<template>
  <div
    :id="`widget-${spec.widget_id}`"
    class="db-responsive-grid-widget__frame"
    :class="{ 'db-responsive-grid-widget__frame--edit': isEditing }"
    role="group"
    :aria-roledescription="_t('Widget')"
    :aria-label="dataTitle ?? spec.effectiveTitle"
  >
    <div v-if="isEditing" class="db-responsive-grid-widget__edit-controls">
      <div
        class="db-responsive-grid-widget__edit-controls-buttons"
        :class="{ 'db-responsive-grid-widget__edit-controls-buttons--compact': rows <= 1 }"
      >
        <ResponsiveGridWidgetButton
          icon-name="db-widget-delete"
          :title="_t('Delete widget')"
          @click="$emit('click:delete')"
        />
        <ResponsiveGridWidgetButton
          icon-name="db-widget-clone"
          :title="_t('Clone widget')"
          @click="$emit('click:clone')"
        />
        <ResponsiveGridWidgetButton
          icon-name="db-widget-edit"
          :title="_t('Edit widget')"
          @click="$emit('click:edit')"
        />
      </div>
    </div>
    <!-- The controls cover the content from the pointer; inert keeps the keyboard out too.
         Vue may render false as inert="false", which still makes it inert. -->
    <div class="db-responsive-grid-widget__content" :inert="isEditing || undefined">
      <MissingFiltersMsg :effective-filter-context="spec.effective_filter_context">
        <DashboardContent
          v-bind="spec"
          @update-time-range="$emit('updateTimeRange', $event)"
          @update-title="dataTitle = $event"
        />
      </MissingFiltersMsg>
    </div>
  </div>
</template>

<style scoped>
.db-responsive-grid-widget__frame {
  --z-index-edit-controls: 4;

  height: 100%;
  width: 100%;
  position: relative;
  overflow: hidden;
  border-radius: var(--border-radius);
}

.db-responsive-grid-widget__frame--edit {
  /* disable selecting text while dragging / resizing widgets */
  user-select: none;

  /* show border, reduce margin to keep size the same */
  margin: -1px;
  border: 1px solid var(--interactive-accent-strongest);

  /* NOTE: the hover effect is defined in ResponsiveGrid.vue */
  transition: border-color 200ms ease;
}

.db-responsive-grid-widget__content,
.db-responsive-grid-widget__edit-controls {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
}

.db-responsive-grid-widget__edit-controls {
  /* this must be above the content and placeholder, but below the resizer */
  z-index: var(--z-index-edit-controls);
  background-color: var(--background-scrim);
}

.db-responsive-grid-widget__edit-controls-buttons {
  position: absolute;
  top: 0;
  right: 0;

  /* align buttons on the right */
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: flex-end;

  /* transition for smooth movement when switching to compact mode */
  transition: right 200ms ease;
}

.db-responsive-grid-widget__edit-controls-buttons--compact {
  /* shift buttons left so the resize handle doesn't cover them */
  right: var(--dimension-8);
}

.db-responsive-grid-widget__edit-controls + .db-responsive-grid-widget__content {
  z-index: calc(var(--z-index-edit-controls) - 1);
}
</style>
