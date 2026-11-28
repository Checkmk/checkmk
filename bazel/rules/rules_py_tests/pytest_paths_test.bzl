"""Verifies the directories that rules_py's pytest_paths rule gives pytest to search.

Unpatched, rules_py 1.13.0 writes an empty line for srcs in the root package, which its pytest
main drops, so a target with srcs there and elsewhere skips the root's tests. See
rules_py-pytest_paths_root_package.patch.
"""

load("@bazel_skylib//lib:unittest.bzl", "analysistest", "asserts")

def _impl(ctx):
    env = analysistest.begin(ctx)
    written = [a.content for a in analysistest.target_actions(env) if a.mnemonic == "FileWrite"]
    asserts.equals(env, [ctx.attr.expected], written, "pytest_paths wrote other directories")
    return analysistest.end(env)

writes_test_paths_test = analysistest.make(_impl, attrs = {"expected": attr.string()})
