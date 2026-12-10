/**
 * Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import 'core-js/stable'
/* eslint-disable import-x/no-namespace -- Needed for exports */
import crossfilter from 'crossfilter2'
import * as d3 from 'd3'
import * as d3Sankey from 'd3-sankey'
import $ from 'jquery'

import '@/modules/callable_functions'
import * as click_action_dispatcher from '@/modules/click_action_dispatcher'
import '@/modules/click_actions'
import { init_enter_submit_dispatcher } from '@/modules/enter_submit'
import * as ts_function_dispatcher from '@/modules/ts_function_dispatcher'

import * as activation from './modules/activation'
import * as ai_assistant from './modules/ai_assistant'
import * as ajax from './modules/ajax'
import * as async_progress from './modules/async_progress'
import * as availability from './modules/availability'
import * as background_job from './modules/background_job'
import * as backup from './modules/backup'
import * as bi from './modules/bi'
import * as dashboard from './modules/dashboard'
import * as element_dragging from './modules/element_dragging'
import * as cmk_figures from './modules/figures/cmk_figures'
import './modules/figures/cmk_figures_plugins'
import { register } from './modules/figures/register'
import * as foldable_container from './modules/foldable_container'
import * as forms from './modules/forms'
import * as graph_integration from './modules/graph_integration'
import * as help from './modules/help'
import * as host_diagnose from './modules/host_diagnose'
import * as hover from './modules/hover'
import * as license_usage_timeseries_graph from './modules/license_usage/license_usage_timeseries_graph'
import * as nodevis from './modules/nodevis/main'
import * as ntop_alerts from './modules/ntop/ntop_alerts'
import * as ntop_flows from './modules/ntop/ntop_flows'
import * as ntop_host_details from './modules/ntop/ntop_host_details'
import * as ntop_top_talkers from './modules/ntop/ntop_top_talkers'
import * as ntop_utils from './modules/ntop/ntop_utils'
import * as number_format from './modules/number_format'
import * as page_menu from './modules/page_menu'
import { initPasswordStrength } from './modules/password_meter'
import * as popup_menu from './modules/popup_menu'
import * as quicksearch from './modules/quicksearch'
import * as selection from './modules/selection'
import * as service_discovery from './modules/service_discovery'
import * as sidebar from './modules/sidebar'
import * as sites from './modules/sites'
import * as sla from './modules/sla'
import { render_stats_table } from './modules/tracking_display'
import * as transfer from './modules/transfer'
import type { RequireConfirmation } from './modules/types'
import * as utils from './modules/utils'
import * as valuespecs from './modules/valuespecs'
import * as views from './modules/views'
import * as visibility_detection from './modules/visibility_detection'
import * as wato from './modules/wato'

click_action_dispatcher.prevent_hash_link_navigation()
register()

ai_assistant.follow_default_open_state()
ai_assistant.reserve_panel_space_before_first_paint()

$(() => {
  utils.update_header_timer()
  const browser_reload = document.querySelector<HTMLMetaElement>('meta[name="cmk-browser-reload"]')
  if (browser_reload) {
    utils.set_reload(parseFloat(browser_reload.content))
  }
  forms.enable_dynamic_form_elements()
  visibility_detection.initialize()
  // TODO: only register when needed?
  element_dragging.register_event_handlers()

  // add a confirmation popup for each for that has a valid confirmation text
  ts_function_dispatcher.init_callable_ts_functions(document)

  // CSP-compatible replacement for inline onclick handlers
  click_action_dispatcher.init_click_action_dispatcher()
  // CSP-compatible replacement for inline onkeydown handlers submitting on Enter
  init_enter_submit_dispatcher()

  document
    .querySelectorAll<HTMLFormElement>('form[data-cmk_form_confirmation]')
    .forEach((form, _) => {
      const confirmation: RequireConfirmation = JSON.parse(form.dataset.cmk_form_confirmation!)
      forms.add_confirm_on_submit(form, confirmation)
    })
})

export const cmk_export = {
  crossfilter: crossfilter,
  d3: d3,
  d3Sankey: d3Sankey,
  cmk: {
    activation: activation,
    ajax: ajax,
    async_progress: async_progress,
    availability: availability,
    background_job: background_job,
    backup: backup,
    bi: bi,
    d3: d3,
    dashboard: dashboard,
    element_dragging: element_dragging,
    figures: cmk_figures,
    foldable_container: foldable_container,
    forms: forms,
    graph_integration: graph_integration,
    help: help,
    host_diagnose: host_diagnose,
    hover: hover,
    license_usage: {
      timeseries_graph: license_usage_timeseries_graph
    },
    nodevis: nodevis,
    ntop: {
      host_details: ntop_host_details,
      alerts: ntop_alerts,
      flows: ntop_flows,
      top_talkers: ntop_top_talkers,
      utils: ntop_utils
    },
    number_format: number_format,
    page_menu: page_menu,
    popup_menu: popup_menu,
    quicksearch: quicksearch,
    render_stats_table: render_stats_table,
    selection: selection,
    service_discovery: service_discovery,
    sidebar: sidebar /* needed for add snapin page */,
    sites: sites,
    sla: sla,
    transfer: transfer,
    ts_function_dispatcher: ts_function_dispatcher,
    utils: utils,
    valuespecs: valuespecs,
    views: views,
    visibility_detection: visibility_detection,
    wato: wato
  }
}

initPasswordStrength()
