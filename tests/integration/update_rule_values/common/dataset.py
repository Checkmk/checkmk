#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The rule value dataset of one base version and edition: its file format.

A dataset is a gzipped Python literal, a dict with these keys:

* "schema": SCHEMA, the version of this layout
* "edition", "base_version": whose rulesets the values are
* "generator_commit": the commit of this repository the generator ran from
* "rulesets": {ruleset name: [value, ...]}, every value the base release's
  form of that ruleset can write, as the base release validated it
* "dropped": {ruleset name: [reason, ...]}, candidates the base release's own
  definition rejected (its bug; see REJECTED_BY_THE_BASE_RELEASE in gaps.py)
* "report": what the generator noted besides, for people, among it
  "enforced_service_items", the rulesets whose empty item it filled in (see
  with_enforced_service_items)

Python literals, not JSON: rule values hold tuples. The test reads them with
ast.literal_eval, as the base site read its own rules.mk.

Every dataset stands alone (the newest of a branch holds everything, so the
dataset of a release no longer supported can go; a published file is never
redeployed). The test merges the pinned datasets of the edition (`merge`): a
value once, with the versions that wrote it, so the work grows with what a
patch release changed, not with the number of releases.
"""

import ast
import gzip
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from tests.testlib.common.version import CMKVersion

SCHEMA: Final = 1

ENFORCED_SERVICE_ITEM: Final = "item"
"""The item the dataset carries where the base release's form wrote an empty one"""

ENV_DATASETS: Final = "RULE_VALUE_DATASETS"
"""The test target lists the pinned datasets' paths here, os.pathsep-separated"""

ENV_PARTS: Final = "RULE_VALUE_PARTS"
"""The test target says here into how many parts the test cuts the merged
dataset, one per shard (see rule_values_test.bzl); unset means one"""

Versions = frozenset[str]
"""Base versions, as the datasets name them ("2.5.0p17")"""


@dataclass(frozen=True)
class Dataset:
    path: Path
    edition: str
    base_version: CMKVersion
    generator_commit: str
    rulesets: Mapping[str, Sequence[object]]
    dropped: Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class Drop:
    """A candidate the base release's own definition rejected"""

    reason: str
    versions: Versions


@dataclass(frozen=True)
class Merged:
    """The datasets of one edition as one: every value once, with its versions"""

    edition: str
    versions: Versions
    """The base versions merged"""
    rulesets: Mapping[str, Sequence[object]]
    """The values the test writes, by ruleset"""
    origins: Mapping[str, Sequence[Versions]]
    """For every value of `rulesets`, by ruleset and index: the versions that wrote it"""
    dropped: Mapping[str, Sequence[Drop]]

    def part(self, index: int, count: int) -> Merged:
        """Every count-th ruleset from the index-th on, by name: one shard's share

        The parts of 0 to count - 1 together are the whole; every check of the
        test judges a ruleset on its own, so a part is checked like the whole.
        """
        names = sorted(set(self.rulesets) | set(self.dropped))[index::count]
        return replace(
            self,
            rulesets={name: self.rulesets[name] for name in names if name in self.rulesets},
            origins={name: self.origins[name] for name in names if name in self.origins},
            dropped={name: self.dropped[name] for name in names if name in self.dropped},
        )


def merge(datasets: Sequence[Dataset]) -> Merged:
    """The datasets of one edition as one, oldest version first

    A value two releases wrote is one value with both versions (compared as
    literals, a dict's key order aside). Each version's values keep their
    order, those a newer release added come after.
    """
    if not datasets:
        raise ValueError("no dataset to merge")
    if len({dataset.edition for dataset in datasets}) != 1:
        raise ValueError(f"datasets of several editions: {[d.path for d in datasets]}")
    rulesets: dict[str, list[object]] = {}
    origins: dict[str, list[set[str]]] = {}
    index_of: dict[str, dict[str, int]] = {}
    dropped: dict[str, dict[str, set[str]]] = {}
    for dataset in sorted(datasets, key=lambda d: d.base_version):
        version = dataset.base_version.version
        for name, values in dataset.rulesets.items():
            for value in values:
                key = repr(_with_sorted_keys(value))
                if (index := index_of.setdefault(name, {}).get(key)) is None:
                    index = index_of[name][key] = len(rulesets.setdefault(name, []))
                    rulesets[name].append(value)
                    origins.setdefault(name, []).append(set())
                origins[name][index].add(version)
        for name, reasons in dataset.dropped.items():
            for reason in reasons:
                dropped.setdefault(name, {}).setdefault(reason, set()).add(version)
    return Merged(
        edition=datasets[0].edition,
        versions=frozenset(dataset.base_version.version for dataset in datasets),
        rulesets=rulesets,
        origins={name: [frozenset(v) for v in versions] for name, versions in origins.items()},
        dropped={
            name: [Drop(reason, frozenset(versions)) for reason, versions in reasons.items()]
            for name, reasons in dropped.items()
        },
    )


def _with_sorted_keys(value: object) -> object:
    """The value with every dict's keys in order, so two spellings compare equal"""
    if isinstance(value, dict):
        return {key: _with_sorted_keys(value[key]) for key in sorted(value, key=repr)}
    if isinstance(value, list):
        return [_with_sorted_keys(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_with_sorted_keys(v) for v in value)
    return value


def load(path: Path) -> Dataset:
    with gzip.open(path, "rt", encoding="utf-8") as file:
        data = ast.literal_eval(file.read())
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"{path}: not a rule value dataset of schema {SCHEMA}")
    return Dataset(
        path=path,
        edition=str(data["edition"]),
        base_version=CMKVersion(str(data["base_version"])),
        generator_commit=str(data["generator_commit"]),
        rulesets={str(name): list(values) for name, values in data["rulesets"].items()},
        dropped={str(name): [str(r) for r in reasons] for name, reasons in data["dropped"].items()},
    )


def pinned_datasets() -> Sequence[Dataset]:
    """The datasets the test target was built with, see rule_values_test.bzl"""
    return [load(Path(path)) for path in os.environ.get(ENV_DATASETS, "").split(os.pathsep) if path]


def file_name(base_version: str, edition: str, serial: int) -> str:
    """Versioned, so the mirror never needs a redeploy: a regenerated dataset
    takes the next serial"""
    return f"rule-values-{base_version}-{edition}-{serial}.repr.gz"


def write(
    path: Path,
    *,
    edition: str,
    base_version: str,
    generator_commit: str,
    rulesets: Mapping[str, Sequence[object]],
    dropped: Mapping[str, Sequence[str]],
    report: Mapping[str, object],
) -> None:
    data = {
        "schema": SCHEMA,
        "edition": edition,
        "base_version": base_version,
        "generator_commit": generator_commit,
        "rulesets": dict(sorted(rulesets.items())),
        "dropped": dict(sorted(dropped.items())),
        "report": dict(report),
    }
    # Without a timestamp the same values give the same bytes, so a second run
    # on the same checkout has the pinned sha256 again.
    with gzip.GzipFile(path, "wb", mtime=0) as file:
        file.write(repr(data).encode("utf-8"))


def without_mirrored_enforced_services(
    rulesets: Mapping[str, Sequence[object]],
) -> Mapping[str, Sequence[object]]:
    """One value of every static_checks ruleset that mirrors a checkgroup_parameters one

    The enforced service rulesets are generated from the check parameter
    rulesets: a value is (plug-in, item, parameters), and the parameters are
    the very values of the checkgroup_parameters ruleset of the same name
    (confirmed on the 2.5.0p17 data: identical in 722 of 737 mirrored
    rulesets, the remaining 15 had no enforced values at all). Their migration
    is the same code; what static_checks adds is the tuple around it, which
    the update handles the same way for every one of them. One value per
    plug-in of a mirrored ruleset covers that, and keeps every plug-in name
    the base release offered for the group (a renamed or regrouped plug-in
    is what the update trips over); the ones without a counterpart keep all.
    """
    return {
        name: _one_per_plugin(values)
        if name.startswith("static_checks:")
        and f"checkgroup_parameters:{name.removeprefix('static_checks:')}" in rulesets
        else values
        for name, values in rulesets.items()
    }


def _one_per_plugin(values: Sequence[object]) -> Sequence[object]:
    """The first value of every plug-in name of an enforced service ruleset's values"""
    first: dict[object, object] = {}
    for value in values:
        plugin = value[0] if isinstance(value, tuple) and value else None
        first.setdefault(plugin, value)
    return list(first.values())


def with_enforced_service_items(
    rulesets: Mapping[str, Sequence[object]],
) -> tuple[Mapping[str, Sequence[object]], Sequence[str]]:
    """The values with ENFORCED_SERVICE_ITEM in place of an empty item, and the
    rulesets that had one

    An enforced service is (plug-in, item, parameters). The generic item field
    of the base release accepted an empty item, so the generator wrote one for
    every plug-in with an item but no item spec. Since werk 22507 Setup rejects
    an empty item and the update reports such a rule instead of migrating it,
    by design. The test cases carry a real item so they test the migration,
    not the werk; any non-empty string passes the generic item field.
    """
    filled: dict[str, Sequence[object]] = {}
    touched = []
    for name, values in rulesets.items():
        if name.startswith("static_checks:") and any(_with_item(v) is not v for v in values):
            touched.append(name)
            filled[name] = [_with_item(v) for v in values]
        else:
            filled[name] = values
    return filled, touched


def _with_item(value: object) -> object:
    match value:
        case (plugin_name, "", parameters):
            return plugin_name, ENFORCED_SERVICE_ITEM, parameters
        case _:
            return value
