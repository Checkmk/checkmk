#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Search previews shown while editing BI rules and aggregations"""

from collections.abc import Mapping, Sequence
from pathlib import Path

from cmk.bi.aggregation import BIAggregation
from cmk.bi.compiler import BICompiler
from cmk.bi.lib import ABCBISearcher, BIHostData, SitesCallback
from cmk.bi.rule import BIRule
from cmk.bi.searcher import BISearcher
from cmk.bi.type_defs import SearchResult
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import SiteId
from cmk.gui.i18n import _
from cmk.livestatus_client import Query
from cmk.livestatus_client.queries import Query as TableQuery
from cmk.livestatus_client.tables import Hosts


def rule_preview(
    rule: BIRule,
    example_arguments: Sequence[str],
    sites_callback: SitesCallback,
    bi_configuration_file: Path,
    *,
    see_all: bool = False,
) -> list[list[SearchResult]]:
    """The search results of each node of the rule, with the rule's arguments set to the examples

    Unless see_all is set, only objects the user may see in BI are searched.
    """
    searcher = _preview_searcher(sites_callback, bi_configuration_file, see_all)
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
    *,
    see_all: bool = False,
) -> list[list[SearchResult]]:
    """The search results of the aggregation's root node

    Unless see_all is set, only objects the user may see in BI are searched.
    """
    searcher = _preview_searcher(sites_callback, bi_configuration_file, see_all)
    try:
        # TODO: start in thread, check timeout
        # Provide performance statistics/advice for bad regex and setups
        return [_finalize(aggregation.node.search.execute({}, searcher))]
    except MKGeneralException as e:
        return [[{_("Error"): str(e)}]]


def _preview_searcher(
    sites_callback: SitesCallback, bi_configuration_file: Path, see_all: bool
) -> ABCBISearcher:
    compiler = BICompiler(bi_configuration_file, sites_callback)
    online_sites = compiler.compute_current_configstatus()["online_sites"]
    compiler.prepare_for_compilation(online_sites)
    if see_all:
        # Nothing to restrict, the query would return all objects anyway
        return compiler.bi_searcher

    searcher = BISearcher()
    searcher.set_hosts(
        _restrict_to_visible(
            compiler.bi_searcher.hosts,
            sites_callback,
            [site_id for site_id, _program_start in online_sites],
        )
    )
    return searcher


def _restrict_to_visible(
    hosts: Mapping[str, BIHostData], sites_callback: SitesCallback, only_sites: list[SiteId]
) -> dict[str, BIHostData]:
    """Drop the hosts and services the user may not see in BI

    The structure data is fetched once for all users, without AuthUser.
    The default query of the sites callback runs with the user's BI
    authorization, so it only returns the hosts the user may see, and
    their services column only lists the services the user may see.

    Services of hosts the user may not see are dropped, even those the
    user is a contact of: BI can only show a service below its host.
    """
    visible_services = {
        (site_id, host_name): set(descriptions)
        for site_id, host_name, descriptions in sites_callback.query(
            Query(TableQuery([Hosts.name, Hosts.services])), only_sites
        )
    }

    kept = {
        key: host for key, host in hosts.items() if (host.site_id, host.name) in visible_services
    }
    return {
        key: host._replace(
            services={
                description: service
                for description, service in host.services.items()
                if description in visible_services[(host.site_id, host.name)]
            },
            children=tuple(child for child in host.children if child in kept),
            parents=tuple(parent for parent in host.parents if parent in kept),
        )
        for key, host in kept.items()
    }


def _finalize(search_results: list[SearchResult]) -> list[SearchResult]:
    if len(search_results) == 0:
        return [{_("No matches"): ""}]
    if len(search_results) == 1 and search_results[0] == {}:
        return [{_("One match without arguments"): ""}]
    return search_results
