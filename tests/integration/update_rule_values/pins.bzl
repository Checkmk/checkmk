"""The rule value datasets the update check runs on, one per edition and base version.

A dataset is what tests/integration/update_rule_values/dataset/make_dataset.py
produced from a site of that base version, published to Nexus upstream-archives
under its versioned name (the repository refuses redeploys, hence the serial in
the name). Add an entry per dataset, and its repository name to the use_repo
of the rule_values extension in MODULE.bazel; the test target of the edition
picks every dataset of its edition up. make_dataset.py prints both lines.
"""

RULE_VALUE_DATASETS = [
    struct(edition = "community", base_version = "2.5.0", file = "rule-values-2.5.0-community-2.repr.gz", sha256 = "09e5d88d3fd09554e99cabb888be0f27c4d31bae3022d83a7bd26a3323c09dff"),
    struct(edition = "pro", base_version = "2.5.0", file = "rule-values-2.5.0-pro-2.repr.gz", sha256 = "f393e50816393d8a59f6099c2c533e9ae187e92a13575ce81b02e6fc4eecb87b"),
    struct(edition = "ultimate", base_version = "2.5.0", file = "rule-values-2.5.0-ultimate-2.repr.gz", sha256 = "25ca6b493a335f1ff32012898332b7d3b7e178fdd8d141c525990a995eae31ce"),
    struct(edition = "ultimatemt", base_version = "2.5.0", file = "rule-values-2.5.0-ultimatemt-2.repr.gz", sha256 = "12ac1de55ce8f6415c68f9dd40e62d7e956fe3015f58369f5b330864831b8417"),
    struct(edition = "cloud", base_version = "2.5.0", file = "rule-values-2.5.0-cloud-2.repr.gz", sha256 = "1dcc50d08e451bc8c824e6dbc6a4193e90022cf90b3729b235ce36153e6c69e9"),
    struct(edition = "community", base_version = "2.5.0p17", file = "rule-values-2.5.0p17-community-1.repr.gz", sha256 = "bb3d3c7a84281f8a037d53ada1764c223538f0b2b900ce66fb77df22ff2b39a0"),
    struct(edition = "pro", base_version = "2.5.0p17", file = "rule-values-2.5.0p17-pro-1.repr.gz", sha256 = "5445788c4baa659ceaba4cffbccf9d5a7dcadf3af6152dea36352ca746814009"),
    struct(edition = "ultimate", base_version = "2.5.0p17", file = "rule-values-2.5.0p17-ultimate-1.repr.gz", sha256 = "1abdc92e5aceb013ac2693ff89334cda64b5d53f797b713fa7bb82d8c09279e5"),
    struct(edition = "ultimatemt", base_version = "2.5.0p17", file = "rule-values-2.5.0p17-ultimatemt-1.repr.gz", sha256 = "7730cb8c81b089b3780e1513a603fdcd815ea09afb8e6dbb978441edbec781a4"),
    struct(edition = "cloud", base_version = "2.5.0p17", file = "rule-values-2.5.0p17-cloud-1.repr.gz", sha256 = "0d8446e4fae287ae6d4d249d0fe3a89ac69285bdb74860fe37740360822cf3ef"),
]

def dataset_repo_name(dataset):
    """The external repository holding the dataset's file, @<name>//file"""
    return "rule_values_{}_{}".format(dataset.edition, dataset.base_version.replace(".", "_"))
