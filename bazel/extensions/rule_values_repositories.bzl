"""Module extension declaring the rule value datasets of the update check.

Test data, not build dependencies: only the targets under
tests/integration/update_rule_values fetch them. Nexus-only, so they need the
internal network. The pins live next to the test, see
tests/integration/update_rule_values/pins.bzl.
"""

load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_file")
load("//:bazel_variables.bzl", "UPSTREAM_MIRROR_URL")
load("//tests/integration/update_rule_values:pins.bzl", "RULE_VALUE_DATASETS", "dataset_repo_name")

def _repos_impl(mctx):
    for dataset in RULE_VALUE_DATASETS:
        http_file(
            name = dataset_repo_name(dataset),
            downloaded_file_path = dataset.file,
            sha256 = dataset.sha256,
            urls = [UPSTREAM_MIRROR_URL + dataset.file],
        )
    return mctx.extension_metadata(reproducible = True)

rule_values = module_extension(implementation = _repos_impl)
