/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Component } from 'vue'

export type SnapinComponents = Record<string, Component>

export class SnapinComponentRegistry {
  private readonly components = new Map<string, Component>()

  public register(components: SnapinComponents): void {
    for (const [type, component] of Object.entries(components)) {
      this.components.set(type, component)
    }
  }

  public get(type: string): Component | undefined {
    return this.components.get(type)
  }
}

export const snapinComponentRegistry = new SnapinComponentRegistry()
