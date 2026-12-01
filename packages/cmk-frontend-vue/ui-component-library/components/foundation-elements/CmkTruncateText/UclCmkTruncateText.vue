<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script lang="ts">
import { type PanelConfigFor } from '@ucl/_ucl/components/detail-page'
import type { ListPropDef, StringPropDef } from '@ucl/_ucl/types/prop-def'

import codeExample from './UclCmkTruncateTextCodeExample.vue?raw'

export const panelConfig = {
  text: {
    type: 'string' as const,
    title: 'Text',
    initialState: 'This is a long text that exceeds the width of its container'
  },
  suffixCount: {
    type: 'number' as const,
    title: 'Suffix count',
    help: 'Number of trailing characters that always stay visible.',
    initialState: 6,
    hiddenWhen: (state) => state['separator'] !== 'none'
  },
  separator: {
    type: 'list' as const,
    title: 'Separator',
    help: 'Keeps the segment after the last separator visible instead of a fixed suffix.',
    options: [
      { title: 'None (suffix count)', name: 'none' },
      { title: 'Hyphen (host names)', name: '-' },
      { title: 'Space (service names)', name: ' ' }
    ],
    initialState: 'none'
  },
  separatorBefore: {
    type: 'string' as const,
    title: 'Separator before',
    help: 'Looks for the separator only before the first occurrence of this, e.g. "." to skip a domain.',
    initialState: '',
    hiddenWhen: (state) => state['separator'] === 'none'
  }
} satisfies PanelConfigFor<typeof CmkTruncateText, 'segment'> & {
  separator: ListPropDef
  separatorBefore: StringPropDef
}
</script>

<script setup lang="ts">
import {
  PanelStateCreator,
  UclDetailPageAccessibility,
  UclDetailPageCodeExample,
  UclDetailPageComponent,
  UclDetailPageHeader,
  UclDetailPageLayout,
  UclPropertiesPanel
} from '@ucl/_ucl/components/detail-page'
import CmkTruncateText, {
  type TruncateTextSegment
} from 'cmk-ui-library/components/CmkTruncateText.vue'
import { untranslated } from 'cmk-ui-library/lib/i18n'

defineProps<{ screenshotMode: boolean }>()

const propState = new PanelStateCreator<typeof CmkTruncateText, 'segment'>().createRef(panelConfig)

const NAMES: { text: string; segment: TruncateTextSegment }[] = [
  { text: 'srv-app-frankfurt-03', segment: { separator: '-' } },
  { text: 'srv-app-frankfurt-07', segment: { separator: '-' } },
  { text: 'w-01', segment: { separator: '-' } },
  { text: 'Interface GigabitEthernet0/1', segment: { separator: ' ' } },
  { text: 'app-redis-02.corp.meridian-retail.com', segment: { separator: '-', before: '.' } },
  { text: 'localhostwithoutanyseparator', segment: { separator: '-' } },
  { text: 'srv-app-frankfurt-averylonglastsegment', segment: { separator: '-' } },
  { text: 'a-averylonglastsegmentafterasingleletter', segment: { separator: '-' } }
]
</script>

<template>
  <UclDetailPageLayout>
    <UclDetailPageHeader>CmkTruncateText</UclDetailPageHeader>

    <UclDetailPageComponent>
      <div class="ucl-cmk-truncate-text">
        <p>
          Truncates in the middle: the start gets an ellipsis while the end stays visible, so paths
          and names stay distinguishable. Hover for the full text. Drag the box's bottom-right
          corner to change its width:
        </p>
        <div class="ucl-cmk-truncate-text__box">
          <CmkTruncateText
            :text="untranslated(propState.text)"
            :suffix-count="propState.suffixCount"
            :segment="
              propState.separator === 'none'
                ? undefined
                : { separator: propState.separator, before: propState.separatorBefore }
            "
          />
        </div>
        <p>
          With a separator, host and service names keep their last segment; the start shrinks first,
          and only a last segment too long on its own gets an ellipsis too. A host name looks for
          its separator before its domain only. A name without the separator truncates at the end:
        </p>
        <div class="ucl-cmk-truncate-text__box ucl-cmk-truncate-text__box--names">
          <CmkTruncateText
            v-for="name in NAMES"
            :key="name.text"
            :text="untranslated(name.text)"
            :segment="name.segment"
          />
        </div>
      </div>

      <template #properties>
        <UclPropertiesPanel v-model="propState" :config="panelConfig" />
      </template>
    </UclDetailPageComponent>

    <UclDetailPageCodeExample :code="codeExample" />

    <UclDetailPageAccessibility :data="[]" />
  </UclDetailPageLayout>
</template>

<style scoped>
.ucl-cmk-truncate-text {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);

  > p {
    margin: 0;
  }
}

/* The text only truncates when its container is narrower than the text. */
.ucl-cmk-truncate-text__box {
  width: 200px;
  max-width: 100%;
  padding: var(--dimension-3);
  border: 1px dashed var(--ux-theme-8);
  resize: horizontal;
  overflow: hidden;
}

.ucl-cmk-truncate-text__box--names {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-3);
  width: 120px;
}
</style>
