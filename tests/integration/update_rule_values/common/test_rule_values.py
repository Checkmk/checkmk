#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Every value a ruleset of a supported base version can hold survives the update.

The pinned datasets of the edition (see pins.bzl) merged, one test per part of
the merge: the target is sharded (rule_values_test.bzl), the runner deals the
collected items round-robin to the shards, so the merge cut into as many parts
as shards is one item per shard. Plus the guard that every released base
version has a dataset.
"""

import os
from typing import Final

import pytest

from cmk.ccc.version import Edition
from cmk.gui.config import Config
from tests.integration.update_rule_values.common.check import (
    actions_loading_rulesets_before,
    ACTIONS_NOT_RUN,
    RATIONALE,
    RULE_REWRITING_ACTIONS,
    RULE_VALUES_FOLDER,
    ruleset_renames,
    SENTINEL_FOLDER,
    SENTINEL_RULESET,
    SENTINEL_VALUE,
    update_actions,
    update_rules,
    violations,
    write_rules,
)
from tests.integration.update_rule_values.common.dataset import ENV_PARTS, merge, pinned_datasets
from tests.testlib.common.version import supported_base_versions

EDITION: Final = os.environ["EDITION"]
DATASETS: Final = pinned_datasets()
PARTS: Final = int(os.environ.get(ENV_PARTS, "1"))


@pytest.mark.parametrize("part", range(PARTS), ids=lambda part: f"part{part + 1}of{PARTS}")
@pytest.mark.usefixtures("request_context", "automation_results", "seeded_site")
def test_every_rule_value_survives_the_update(
    config: Config, test_edition: Edition, part: int
) -> None:
    for pinned in DATASETS:
        assert pinned.edition == EDITION, f"{pinned.path} is a dataset of another edition"
    dataset = merge(DATASETS).part(part, PARTS)

    write_rules(config, RULE_VALUES_FOLDER, dataset.rulesets)
    write_rules(config, SENTINEL_FOLDER, {SENTINEL_RULESET: [SENTINEL_VALUE]})
    outcomes = update_rules(config, test_edition)
    first = outcomes[RULE_VALUES_FOLDER]
    sentinel_problems = outcomes[SENTINEL_FOLDER].problems

    # The migrations must be idempotent: the transformed values go through once more.
    write_rules(config, RULE_VALUES_FOLDER, first.values)
    second = update_rules(config, test_edition)[RULE_VALUES_FOLDER]

    failures = violations(dataset, first, second, sentinel_problems, renames=ruleset_renames())
    assert not failures, "\n".join(["", *failures, "", RATIONALE])


@pytest.mark.usefixtures("request_context")
def test_every_action_rewriting_rules_runs_in_the_check(test_edition: Edition) -> None:
    """An update action added before the rulesets action is run here or named as not run

    Otherwise the check feeds the transformation what the real update never
    feeds it, and lists the ruleset as a gap of the check instead of the update.
    """
    loading = set(actions_loading_rulesets_before(update_actions(test_edition)))
    assert loading <= RULE_REWRITING_ACTIONS | set(ACTIONS_NOT_RUN), (
        f"update action(s) {sorted(loading - RULE_REWRITING_ACTIONS - set(ACTIONS_NOT_RUN))} load"
        " the rulesets before the rulesets action: add them to RULE_REWRITING_ACTIONS in"
        " check.py if they change rules, or to ACTIONS_NOT_RUN with the reason"
    )
    assert RULE_REWRITING_ACTIONS - loading <= {"migrate_custom_query_rules"}, (
        f"{sorted(RULE_REWRITING_ACTIONS - loading)} in RULE_REWRITING_ACTIONS are not update"
        " actions of this edition loading the rulesets before the rulesets action any more"
    )


UNGUARDED_BRANCH: Final = "2.5.0"
"""The branch the guard leaves out: 2.5 predates this package. Its datasets
(2.5.0 and 2.5.0p17, pins.bzl) were made once with a derivative of the dataset
tool that is not in the repository (dataset/README.md, "The 2.5 datasets"),
and no further 2.5 datasets will be made. From 3.0.0 on the release process
makes the datasets of every release (README.md, "Making a new dataset")."""


# A release without a dataset blocks every target of its edition here. Until
# the dataset is pinned, a release-blocking ticket and this marker bridge it:
# @pytest.mark.skip(reason="CMK-NNNNN: no dataset of 3.0.0pN yet")
def test_every_supported_base_version_has_a_dataset() -> None:
    """A supported release needs a dataset, see dataset/README.md

    Fails for a supported version of a guarded branch without a dataset, and
    for a pinned dataset of a version no longer supported: the pin can go.
    """
    present = {dataset.base_version.version for dataset in DATASETS}
    supported = {v.version for v in supported_base_versions()}
    missing = {v for v in supported - present if not _on_branch(v, UNGUARDED_BRANCH)}
    assert not missing, (
        f"{EDITION}: no rule value dataset for base version(s) {sorted(missing)}"
        f" (pinned: {sorted(present)}).\n"
        "A released version the update has to support has no dataset yet. The release"
        " process makes one; by hand:\n"
        "  tests/integration/update_rule_values/dataset/README.md\n"
        "Until it is pinned, uncomment the skip marker above this test, with a\n"
        "release-blocking ticket."
    )
    surplus = present - supported
    assert not surplus, (
        f"{EDITION}: the datasets of {sorted(surplus)} are pinned but"
        " tests/testlib/common/supported_base_versions.json no longer lists the"
        " version(s): drop their entries from pins.bzl and the use_repo of MODULE.bazel."
    )


def _on_branch(version: str, branch: str) -> bool:
    """Whether the version is the branch's base release or one of its patch releases"""
    return version == branch or version.startswith(f"{branch}p")
