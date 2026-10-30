"""The test target of one edition of the rule value update check."""

load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//tests/integration/update_rule_values:pins.bzl", "RULE_VALUE_DATASETS", "dataset_repo_name")

# The merged datasets take some five minutes in one piece; the test cuts them
# into this many parts, one per shard, each paying the setup once.
PARTS = 4

def rule_values_test(name, edition, deps = []):
    """A py_cmk_test running the check on every pinned dataset of the edition.

    Sharded: the test makes one item per part of the merged datasets (PARTS,
    handed over as RULE_VALUE_PARTS), plus the two guards and the dataset
    tool's enumeration test; the runner deals the items to the shards.

    Args:
        name: the target name, the edition by convention.
        edition: the long edition name; selects the datasets and is the EDITION
            the fixtures register the plug-ins of.
        deps: the edition's aggregate target (//cmk/editions:<edition>), so the
            update sees every ruleset the edition ships.
    """
    datasets = [
        "@{}//file".format(dataset_repo_name(dataset))
        for dataset in RULE_VALUE_DATASETS
        if dataset.edition == edition
    ]
    py_cmk_test(
        name = name,
        size = "large",
        srcs = [],
        data = datasets,
        env = {
            "EDITION": edition,
            "RULE_VALUE_DATASETS": ":".join(["$(rootpath {})".format(dataset) for dataset in datasets]),
            "RULE_VALUE_PARTS": str(PARTS),
        },
        # One shard per part, one each for the two guards, one for the dataset
        # tool's enumeration test (two minutes on its own): the runner deals
        # the items round-robin, so every item gets a shard of its own.
        shard_count = PARTS + 3,
        # Two to three minutes per target: the change validation leaves the
        # tag out (buildscripts/scripts/stages.yml), the post merge
        # test-unit-all job runs it. Before pushing a migration, run the
        # edition's target by name.
        tags = ["too-slow-for-cv"],
        use_project_pytest_config = True,
        visibility = ["//visibility:private"],
        deps = deps + [
            "//tests/integration/update_rule_values:conftest",
            "//tests/integration/update_rule_values/common",
            # Its test_generation.py: the dataset tool handles every ruleset
            # of this checkout, one more item for the shards.
            "//tests/integration/update_rule_values/dataset",
        ],
    )
