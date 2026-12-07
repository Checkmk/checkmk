/**
 * Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { SidebarSnapin } from 'cmk-shared-typing/typescript/sidebar'
import usei18n from 'cmk-ui-library/lib/i18n'
import type { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { ServiceBase } from 'cmk-ui-library/lib/service/base'
import { type Ref, ref } from 'vue'

import { SIDEBAR_UPDATE_SNAPIN_CONTENT_EVENT } from './constants'
import { SidebarApiClient } from './sidebar-api-client'
import type { OnUpdateSnapinContent, SidebarSnapinContents } from './type-defs'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
declare const cmk: any

const { _t } = usei18n()
const active = ref<boolean>(true)

/** Long enough for a rendering of another request to be cached, short enough to go unnoticed. */
const SNAPIN_BEING_RENDERED_RETRY_DELAY_MS = 2000

export class SidebarService extends ServiceBase {
  public snapinsRef = ref<SidebarSnapin[]>([])
  protected snapinContents: SidebarSnapinContents = {}
  protected showMoreActive: { [key: string]: Ref<boolean> } = {}
  protected api = new SidebarApiClient()
  protected restart_since: number = 0
  private refreshMissedWhileHidden = false
  private refreshTimer: ReturnType<typeof setInterval> | undefined
  private emptyAndBeingRendered = new Set<string>()
  private beingRenderedRetryTimer: ReturnType<typeof setTimeout> | undefined

  public constructor(
    protected snapins: SidebarSnapin[],
    protected updateInterval: number,
    shortCutService: KeyShortcutService
  ) {
    super('sidebar-service', shortCutService)

    this.init()
  }

  public toggleShowMoreLess(name: string) {
    if (this.showMoreActive[name]) {
      this.showMoreActive[name].value = !this.showMoreActive[name].value
      void this.api.getToggleShowMoreLess(name, this.showMoreActive[name]?.value ? 'on' : 'off')
    }
  }

  public showMoreIsActive(name: string): boolean {
    return this.showMoreActive[name]?.value || false
  }

  public onUpdateSnapinContent(callback: OnUpdateSnapinContent) {
    this.pushCallBack('update-snapin-content', callback)
  }

  public getSnapinContent(name: string): Promise<string> {
    return new Promise((resolve) => {
      this.awaitSnapinContent(name, resolve)
    })
  }

  public async getAvailableSnapins(): Promise<SidebarSnapin[]> {
    const snapins = await this.api.getAvailableSidebarSnapins()

    const contents: SidebarSnapinContents = {}

    for (const s of snapins) {
      if (s.content) {
        this.snapinContents[s.name] = contents[s.name] = s.content
      }
    }

    setTimeout(() => {
      this.dispatchCallback('update-snapin-content', contents)
    })

    return snapins
  }

  public async persistSnapinToggleState(name: string, state: 'open' | 'closed') {
    return this.api.setSidebarSnapinState(name, state)
  }

  public async addSnapin(snapin: SidebarSnapin): Promise<void> {
    const res = await this.api.addSidebarSnapin(snapin)

    const added: SidebarSnapin = { ...snapin }
    delete added.component
    if (res.component) {
      added.component = res.component
    }
    this.snapins.push(added)
    this.setSnapinsRef()

    const contents: SidebarSnapinContents = {}
    this.snapinContents[snapin.name] = contents[snapin.name] = res.content

    setTimeout(() => {
      this.dispatchCallback('update-snapin-content', contents)
    })
  }

  public async removeSnapin(name: string): Promise<void> {
    await this.api.setSidebarSnapinState(name, 'off')
    this.snapins = this.snapins.filter((s) => s.name !== name)
    this.setSnapinsRef()
  }

  public async moveSnapin(initIndex: number, endIndex: number): Promise<void> {
    if (initIndex + 1 === endIndex) {
      return
    }

    const movedSnapin = this.snapins[initIndex]
    let beforeSnapin = this.snapins[endIndex]
    let beforeIndex = endIndex

    if (initIndex < endIndex) {
      beforeSnapin = this.snapins[endIndex - 1]
      beforeIndex = endIndex - 1
    }

    if (movedSnapin) {
      const snapins = this.snapins.filter((s) => s.name !== movedSnapin.name)

      if (beforeSnapin) {
        snapins.splice(beforeIndex, 0, movedSnapin)
      } else {
        snapins.push(movedSnapin)
      }

      this.snapins = snapins
      this.setSnapinsRef()

      await this.api.moveSnapin(movedSnapin.name, beforeSnapin?.name)
    }
  }

  public static toggle(): void {
    active.value = !active.value
    cmk.sidebar.toggle_sidebar()
    /*
    This is the way to disable the sidebar in the future. Will be enable as soon as the iframe is removed
    */
    // const container = document.getElementById('sidebar')
    // if (container) {
    //   if (active.value) {
    //     container?.classList.add('unfolded')
    //   } else {
    //     container?.classList.remove('unfolded')
    //   }
    // }
  }

  public static isActive(): boolean {
    return active.value
  }

  protected awaitSnapinContent(
    name: string,
    resolve: (value: string | PromiseLike<string>) => void
  ) {
    if (this.snapinContents[name]) {
      resolve(this.snapinContents[name])
    } else {
      setTimeout(() => {
        this.awaitSnapinContent(name, resolve)
      }, 200)
    }
  }

  public snapinHasFocus(name: string): boolean {
    return document.getElementById(`snapin_${name}`)?.matches(':focus-within') ?? false
  }

  /**
   * The server answers "" for a snap-in it leaves unchanged and null for one that another request
   * is rendering. Such a snap-in that shows nothing yet is asked for again every few seconds until
   * it gets content, so it shows up soon after that rendering is cached.
   */
  public async updateSnapinContent(names: string[], useCache: boolean = true) {
    const namesToUpdate = names.filter(
      (name) => !this.snapinHasFocus(name) && !this.isComponentSnapin(name)
    )
    if (namesToUpdate.length === 0) {
      return
    }

    const contents = await this.api.getSidebarSnapinContents(
      namesToUpdate,
      this.restart_since,
      useCache
    )
    this.restart_since = Math.floor(new Date().getTime() / 1000)

    for (const key of Object.keys(contents)) {
      const content = contents[key]
      if (content === null) {
        delete contents[key]
        if (!this.snapinContents[key]) {
          this.emptyAndBeingRendered.add(key)
        }
        continue
      }
      this.emptyAndBeingRendered.delete(key)
      if (content === '') {
        delete contents[key]
        continue
      }
      if (typeof content === 'string') {
        this.snapinContents[key] = content
      }
    }
    this.dispatchCallback('update-snapin-content', contents)

    this.scheduleBeingRenderedRetry()
  }

  private isComponentSnapin(name: string): boolean {
    return this.snapins.some((s) => s.name === name && Boolean(s.component))
  }

  private scheduleBeingRenderedRetry() {
    if (this.beingRenderedRetryTimer !== undefined || this.emptyAndBeingRendered.size === 0) {
      return
    }
    this.beingRenderedRetryTimer = setTimeout(() => {
      this.beingRenderedRetryTimer = undefined
      const names = [...this.emptyAndBeingRendered].filter((name) => !this.snapinContents[name])
      this.emptyAndBeingRendered.clear()
      if (names.length > 0) {
        void this.updateSnapinContent(names)
      }
    }, SNAPIN_BEING_RENDERED_RETRY_DELAY_MS)
  }

  private setSnapinsRef() {
    this.snapinsRef.value = this.snapins.slice()
  }

  private init() {
    this.setSnapinsRef()
    const embeddedContents: SidebarSnapinContents = {}
    for (const s of this.snapins) {
      this.snapinContents[s.name] = s.content ?? null
      if (s.content) {
        embeddedContents[s.name] = s.content
      }

      if (s.has_show_more_items) {
        this.showMoreActive[s.name] = ref<boolean>(s.show_more_active || false)
      }
    }

    for (const modifier of [{ alt: true }, { ctrl: true }]) {
      for (const shift of [false, true]) {
        this.registerShortCut(
          {
            key: ['/'],
            ...modifier,
            shift,
            scope: _t('Sidebar'),
            description: _t('Toggle sidebar')
          },
          SidebarService.toggle
        )
      }
    }

    this.enableShortCuts()

    if (Object.keys(embeddedContents).length > 0) {
      setTimeout(() => {
        this.dispatchCallback('update-snapin-content', embeddedContents)
      })
    }
    void this.updateSnapinContent(this.snapins.filter((s) => !s.content).map((s) => s.name))
    this.initPeriodically()
    this.initEventListener()
  }

  private async handleNewSnapinContent(event: CustomEvent) {
    this.snapinContents[event.detail.name] = event.detail.content

    const contents: SidebarSnapinContents = {}
    contents[event.detail.name] = event.detail.content

    this.dispatchCallback('update-snapin-content', contents)
  }

  private async handleUpdateSnapinContent(event: CustomEvent) {
    await this.updateSnapinContent([event.detail.name], false)
  }

  private initEventListener() {
    window.addEventListener(
      'sidebar-new-snapin-content',
      this.handleNewSnapinContent.bind(this) as unknown as EventListener
    )

    window.addEventListener(
      SIDEBAR_UPDATE_SNAPIN_CONTENT_EVENT,
      this.handleUpdateSnapinContent.bind(this) as unknown as EventListener
    )
  }

  private initPeriodically() {
    this.startRefreshTimer()

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && this.refreshMissedWhileHidden) {
        this.refreshMissedWhileHidden = false
        this.refreshPeriodically()
        this.startRefreshTimer()
      }
    })
  }

  private startRefreshTimer() {
    clearInterval(this.refreshTimer)
    this.refreshTimer = setInterval(() => {
      if (document.hidden) {
        this.refreshMissedWhileHidden = true
        return
      }
      this.refreshPeriodically()
    }, this.updateInterval * 1000)
  }

  private refreshPeriodically() {
    void this.updateSnapinContent(
      this.snapins.filter((s) => s.refresh_regularly || s.refresh_on_restart).map((s) => s.name)
    )
  }
}
