#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Search previews shown while editing BI rules and aggregations"""

from collections.abc import Sequence
from pathlib import Path

from cmk.bi.aggregation import BIAggregation
from cmk.bi.compiler import BICompiler
from cmk.bi.lib import ABCBISearcher, SitesCallback
from cmk.bi.rule import BIRule
from cmk.bi.type_defs import SearchResult
from cmk.ccc.exceptions import MKGeneralException
from cmk.gui.i18n import _


def rule_preview(
    rule: BIRule,
    example_arguments: Sequence[str],
    sites_callback: SitesCallback,
    bi_configuration_file: Path,
) -> list[list[SearchResult]]:
    """The search results of each node of the rule, with the rule's arguments set to the examples"""
    searcher = _preview_searcher(sites_callback, bi_configuration_file)
    macros = {
        f"${name}$": value
        for name, value in zip(rule.params.arguments, example_arguments, strict=False)
    }

    response = []
    for node in rule.nodes:
        try:
            # TODO: start in thread, check timeout
            # Provide performance statistics/advice for bad regex and setups
            search_results = node.search.execute(macros, searcher)
            response.append(_finalize([{**macros, **result} for result in search_results]))
        except MKGeneralException as e:
            response.append([{_("Error"): str(e)}])
    return response


def aggregation_preview(
    aggregation: BIAggregation,
    sites_callback: SitesCallback,
    bi_configuration_file: Path,
) -> list[list[SearchResult]]:
    """The search results of the aggregation's root node"""
    searcher = _preview_searcher(sites_callback, bi_configuration_file)
    try:
        # TODO: start in thread, check timeout
        # Provide performance statistics/advice for bad regex and setups
        return [_finalize(aggregation.node.search.execute({}, searcher))]
    except MKGeneralException as e:
        return [[{_("Error"): str(e)}]]


def _preview_searcher(sites_callback: SitesCallback, bi_configuration_file: Path) -> ABCBISearcher:
    compiler = BICompiler(bi_configuration_file, sites_callback)
    compiler.prepare_for_compilation(compiler.compute_current_configstatus()["online_sites"])
    return compiler.bi_searcher


def _finalize(search_results: list[SearchResult]) -> list[SearchResult]:
    if len(search_results) == 0:
        return [{_("No matches"): ""}]
    if len(search_results) == 1 and search_results[0] == {}:
        return [{_("One match without arguments"): ""}]
    return search_results
