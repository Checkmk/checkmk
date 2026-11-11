<!--
Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->

<script setup lang="ts">
import { type MainMenuConfig, type NavItemIdEnum } from 'cmk-shared-typing/typescript/main_menu'
import CmkPopupDialog from 'cmk-ui-library/components/CmkPopupDialog.vue'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { computed, onMounted, onUnmounted, provide, ref } from 'vue'

import { MainMenuService } from '@/main-menu/lib/main-menu-service'
import { getNavToggle } from '@/main-menu/lib/nav-toggles'
import { type UserPopupMessageRef } from '@/main-menu/lib/type-defs'

import NavItem from './components/NavItem.vue'
import NavToggleItem from './components/NavToggleItem.vue'
import SidebarToggle from './components/SidebarToggle.vue'
import ItemPopup from './components/popup/ItemPopup.vue'
import PopupBackdrop from './components/popup/PopupBackdrop.vue'
import { lazyMainMenuItemVueAppLoaders } from './provider/item-vue-apps'
import { mainMenuKey } from './provider/main-menu'

const props = defineProps<MainMenuConfig>()
const iFrames = document.getElementsByTagName('iframe')
const mainMenu = new MainMenuService(
  props.main,
  props.user,
  new KeyShortcutService(window, iFrames, iFrames)
)
provide(mainMenuKey, mainMenu)
onUnmounted(() => mainMenu.dispose())

const registeredToggles = computed(() =>
  (props.toggles ?? []).flatMap((item) => {
    const navToggle = getNavToggle(item.id)
    return navToggle ? [{ item, navToggle }] : []
  })
)

const usePopupMessages = ref<UserPopupMessageRef[]>([])

function onClick(id: NavItemIdEnum) {
  if (mainMenu.isNavItemActive(id)) {
    mainMenu.close()
  } else {
    mainMenu.navigate(id)
  }
}

mainMenu.onUserPopupMessages((msgs) => {
  usePopupMessages.value = msgs
})

function navElClick(e: MouseEvent) {
  if (e.target instanceof HTMLUListElement) {
    if (e.target.id === 'main-menu') {
      mainMenu.close()
    }
  }
}

onMounted(() => {
  // Warm the lazily-loaded nav popup chunks in the background once the
  // navigation is mounted and interactive, so they are ready before the user
  // opens the corresponding popup. Errors are ignored: the popup itself
  // retries the load on demand.
  const warm = () => {
    for (const load of Object.values(lazyMainMenuItemVueAppLoaders)) {
      void load().catch(() => {})
    }
  }
  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(warm)
  } else {
    setTimeout(warm, 0)
  }
})
</script>

<template>
  <nav :class="{ 'mm-app--small': props.hide_item_title }" @click="navElClick">
    <a id="home" :href="props.start.url || '/'" :title="props.start.title" target="_self">
      <img
        :src="
          props.start.icon_path || props.hide_item_title
            ? 'themes/facelift/images/icon_checkmk_logo_min.svg'
            : 'themes/facelift/images/icon_checkmk_logo.svg'
        "
      />
    </a>
    <ul id="main-menu">
      <NavToggleItem
        v-for="{ item, navToggle } in registeredToggles"
        :key="`nav-toggle-${item.id}`"
        :item="item"
        :nav-toggle="navToggle"
        :hide-item-title="props.hide_item_title"
      />
      <NavItem
        v-for="item in props.main"
        :key="`nav-item-${item.id}`"
        :item="item"
        :hide-item-title="props.hide_item_title"
        :active="mainMenu.isNavItemActive(item.id)"
        @click.stop="onClick(item.id)"
      />
    </ul>
    <ul id="user-menu">
      <NavItem
        v-for="item in props.user"
        :key="item.id"
        :item="item"
        :hide-item-title="props.hide_item_title"
        :active="mainMenu.isNavItemActive(item.id)"
        @click.stop="onClick(item.id)"
      />
      <SidebarToggle :hide-item-title="props.hide_item_title" />
    </ul>
    <template
      v-for="item in props.main.concat(props.user).filter((i) => i.type === 'item')"
      :key="`nav-popup-${item.id}`"
    >
      <PopupBackdrop v-show="mainMenu.isNavItemActive(item.id)">
        <ItemPopup :item="item" :active="mainMenu.isNavItemActive(item.id)" />
      </PopupBackdrop>
    </template>
  </nav>
  <CmkPopupDialog
    v-for="msg in usePopupMessages"
    :key="msg.id"
    :open="msg.open"
    :title="msg.title as TranslatedString"
    :text="msg.text as TranslatedString"
    @close="
      () => {
        mainMenu.markMessageRead(msg.id)
        msg.open = false
      }
    "
  />
</template>

<style scoped>
nav {
  display: flex;
  flex-direction: column;
  float: left;
  width: 64px;
  height: 100%;
  position: fixed;
  background: var(--default-nav-bg-color);
  left: 0;
  top: 0;

  #home {
    display: flex;
    justify-content: center;
    align-items: center;
    height: 58px;
    width: 100%;

    img {
      width: 48px;
      height: 48px;
    }
  }

  &.mm-app--small {
    width: 48px;

    #home {
      img {
        width: 28px;
        height: 28px;
      }
    }
  }

  ul {
    padding: 0;
    margin: 0;
    list-style: none;
    display: flex;
    flex-direction: column;
    align-items: center;

    &#main-menu {
      flex-grow: 1;
    }
  }
}
</style>
