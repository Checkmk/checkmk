<!--
Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import type { NavItemIdEnum, NavItemTopicEntry } from 'cmk-shared-typing/typescript/main_menu'
import CmkDynamicIcon from 'cmk-ui-library/components/CmkIcon/CmkDynamicIcon/CmkDynamicIcon.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import { onBeforeUnmount } from 'vue'

import { showCheatSheet } from '@/lib/keyboard-cheat-sheet/cheatSheetKey'

import { getInjectedMainMenu } from '@/main-menu/provider/main-menu'

import NavItemTopicEntryLink from './NavItemTopicEntryLink.vue'

const mainMenu = getInjectedMainMenu()

const props = defineProps<{
  entry: NavItemTopicEntry
  navItemId: NavItemIdEnum
}>()

// Shown while the entry is hovered or focused; either may end while the other goes on.
let hovered = false
let focused = false

function revealKeyboardHelp(): void {
  if (props.entry.reveals_keyboard_help) {
    showCheatSheet(hovered || focused)
  }
}

function setHovered(next: boolean): void {
  hovered = next
  revealKeyboardHelp()
}

function setFocused(next: boolean): void {
  focused = next
  revealKeyboardHelp()
}

onBeforeUnmount(() => {
  if (props.entry.reveals_keyboard_help) {
    showCheatSheet(false)
  }
})

function clickLi(entry: NavItemTopicEntry) {
  if (entry.reveals_keyboard_help) {
    return
  }

  if (entry.toggle) {
    void mainMenu.toggleEntry(entry.toggle.mode, entry.toggle.reload)
    return
  }

  if (entry.mode === 'multilevel') {
    mainMenu.showAllEntriesOfTopic(props.navItemId, entry)
    return
  }

  mainMenu.close()
}
</script>

<template>
  <li
    :id="entry.id"
    @click="clickLi(entry)"
    @mouseenter="setHovered(true)"
    @mouseleave="setHovered(false)"
    @focusin="setFocused(true)"
    @focusout="setFocused(false)"
  >
    <div v-if="entry.mode === 'indented'" class="mm-nav-item-topic-entry">
      <CmkHeading type="h4" class="mm-nav-item-topic-entry__indented-header">
        <span v-if="entry.icon" class="mm-nav-item-topic-entry__header-icon">
          <CmkDynamicIcon :spec="entry.icon" />
        </span>
        <span>{{ entry.title }}</span>
      </CmkHeading>
      <ul>
        <NavItemTopicEntry
          v-for="subEntry in entry.entries"
          :key="subEntry.title"
          :entry="subEntry"
          :nav-item-id="navItemId"
        />
      </ul>
    </div>
    <NavItemTopicEntryLink v-else :entry="entry" :nav-item-id="navItemId"></NavItemTopicEntryLink>
  </li>
</template>

<style scoped>
li {
  list-style-type: none;
  margin-left: 26px;
  display: flex;
  align-items: center;

  .mm-nav-item-topic-entry {
    display: flex;
    flex-direction: column;

    ul {
      padding: 0;

      li {
        margin: 0;
      }
    }

    .mm-nav-item-topic-entry__indented-header {
      display: flex;
      flex-direction: row;
      align-items: center;
      margin-top: var(--dimension-5);

      .mm-nav-item-topic-entry__header-icon {
        margin-right: var(--dimension-4);
      }
    }
  }
}
</style>
